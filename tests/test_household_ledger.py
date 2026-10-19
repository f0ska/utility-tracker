"""Ledger command population, isolation and historical-account observations."""
from decimal import Decimal

from adapters.household_ledger import HouseholdLedger
from application.desktop_billing_workflow import DesktopHouseholdBillingWorkflow
from application.desktop_contract import SubmitHouseholdFinancial
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from core.households import HouseholdError
from tests.test_household_periods import HouseholdFixture


class HouseholdLedgerTests(HouseholdFixture):
    def setUp(self):
        super().setUp()
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        self.save(self.a, '2026-01', '110')
        self.save(self.b, '2026-01', '107')
        self.ledger = HouseholdLedger(self.store, self.a)
        self.other = HouseholdLedger(self.store, self.b)
        self.account = self.accounts[self.a].account_id
        self.service = self.services[self.a].service_id

    def counts(self):
        return tuple(self.conn.execute('SELECT count(*) FROM household_' + table).fetchone()[0] for table in ('payments', 'payment_reversals', 'adjustments', 'adjustment_reversals', 'skips', 'skip_reversals'))

    def test_old_account_credit_stays_and_old_debt_can_be_paid(self):
        new = self.store.create_account(self.a, 'New')
        self.store.assign_service(self.a, self.service, '2026-02', new.account_id, self.plan.plan_id, expected_revision=0)
        self.save(self.a, '2026-02', '120')
        fact = self.ledger.append_payment('2026-01', self.service, Decimal(200), '2026-02-10')
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(77))
        self.assertEqual(self.ledger.get(new.account_id).balance, Decimal(-123))
        self.ledger.reverse_payment(self.account, fact, 'Wrong payment')
        self.ledger.append_account_payment(self.account, '2026-02', Decimal(123), '2026-02-10')
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(0))
        self.assertEqual(self.ledger.get(new.account_id).balance, Decimal(-123))
        self.assertEqual(len(self.ledger.accounts()), 2)

    def test_shared_account_totals_and_alternate_provider_amounts(self):
        # Two new February instances share the original financial account.
        self.add_service(self.a, 'a', 'Hot water')
        self.save(self.a, '2026-02', '120')
        settled = self.ledger.get(self.account)
        self.assertEqual([p.amount for p in settled.periods], [Decimal(123), Decimal(246)])
        self.assertEqual(settled.balance, Decimal(-369))
        self.ledger.update_billed('2026-01', self.service, Decimal(100))
        self.ledger.append_payment('2026-01', self.service, Decimal(100), '2026-02-10')
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(-246))

    def test_skip_adjustment_and_all_reversals_are_append_only(self):
        self.ledger.append_skip('2026-01', self.service)
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(0))
        before = self.counts()
        with self.assertRaises(HouseholdError):
            self.ledger.append_payment('2026-01', self.service, Decimal(1), '2026-02-10')
        self.assertEqual(self.counts(), before)
        self.ledger.reverse_skip('2026-01', self.service, 'Restore')
        adjustment = self.ledger.append_adjustment(self.account, '2025-12', Decimal(30), 'Opening correction')
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(-93))
        self.ledger.reverse_adjustment(self.account, adjustment, 'Undo')
        self.assertEqual(self.ledger.get(self.account).balance, Decimal(-123))
        self.assertEqual(self.counts(), (0, 0, 1, 1, 1, 1))

    def test_foreign_ids_duplicate_reversal_and_invalid_commands_have_no_facts(self):
        foreign = self.other.append_account_payment(self.accounts[self.b].account_id, '2026-01', Decimal(87), '2026-02-10')
        before = self.counts()
        failures = (
            lambda: self.ledger.reverse_payment(self.account, foreign, 'Foreign'),
            lambda: self.ledger.append_account_payment(self.accounts[self.b].account_id, '2026-01', Decimal(1), '2026-02-10'),
            lambda: self.ledger.append_payment('2026-01', self.services[self.b].service_id, Decimal(1), '2026-02-10'),
            lambda: self.ledger.append_payment('2026-01', self.service, Decimal('NaN'), '2026-02-10'),
            lambda: self.ledger.append_adjustment(self.account, '2026-13', Decimal(1), 'Invalid'),
            lambda: self.ledger.append_adjustment(self.account, '2026-01', Decimal(0), 'Invalid'),
            lambda: self.ledger.append_skip('2026-01', self.services[self.b].service_id),
        )
        for failure in failures:
            with self.assertRaises(HouseholdError):
                failure()
            self.assertEqual(self.counts(), before)
        fact = self.ledger.append_payment('2026-01', self.service, Decimal(1), '2026-02-10')
        self.ledger.reverse_payment(self.account, fact, 'Undo')
        before = self.counts()
        with self.assertRaises(HouseholdError):
            self.ledger.reverse_payment(self.account, fact, 'Again')
        self.assertEqual(self.counts(), before)

    def test_retained_context_revision_and_account_only_commands(self):
        from application.desktop_contract import ConflictError
        selection = DesktopHouseholdWorkflow(self.store)
        selection.select_household(self.a)
        workflow = DesktopHouseholdBillingWorkflow(selection, lambda h: HouseholdLedger(self.store, h))
        form = workflow.financial_form('2026-01', service_id=self.service)
        selection.select_household(self.b)
        with self.assertRaises(ConflictError):
            workflow.submit_financial(SubmitHouseholdFinancial(form, 'skip'))
        selection.select_household(self.a)
        form = workflow.financial_form('2026-01', service_id=self.service)
        self.ledger.update_billed('2026-01', self.service, Decimal(99))
        with self.assertRaises(ConflictError):
            workflow.submit_financial(SubmitHouseholdFinancial(form, 'skip'))
        form = workflow.financial_form('2026-02', account_id=self.account)
        fact = workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(50), '2026-02-10'))
        self.assertEqual(workflow.account_payments(selection.context, self.account)[0].fact_id, fact)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'reverse_payment', fact_id=fact, reason='Undo'))
        self.assertEqual(self.ledger.list_payments(self.account), ())
