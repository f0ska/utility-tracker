"""Ledger command population, isolation and historical-account observations."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from adapters.household_ledger import HouseholdLedger
from application.desktop.billing_workflow import (
    USER_FINANCIAL_REFUSALS,
    DesktopHouseholdBillingWorkflow,
)
from application.desktop.contract import SubmitHouseholdFinancial, ValidationError
from application.desktop.household_workflow import DesktopHouseholdWorkflow
from core.households import HouseholdError
from presentation.command_errors import command_error_message, is_user_text
from tests.household_records import disconnect_service, list_payments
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

    def test_every_refusal_passed_to_the_user_is_worded_for_them(self):
        self.assertEqual([], [
            reason for reason in sorted(USER_FINANCIAL_REFUSALS)
            if not is_user_text(command_error_message(ValidationError(reason)))
        ])

    def test_retained_context_revision_and_account_only_commands(self):
        from application.desktop.contract import ConflictError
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
        self.assertEqual(list_payments(self.ledger, self.account)[0].fact_id, fact)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'reverse_payment', fact_id=fact, reason='Undo'))
        self.assertEqual(list_payments(self.ledger, self.account), ())


    def test_closed_account_validates_retained_payments_and_keeps_source_month(self):
        today = date(2026, 1, 25)

        def ledger_for(household):
            return HouseholdLedger(self.store, household, clock=lambda: today)

        ledger = ledger_for(self.a)
        selection = DesktopHouseholdWorkflow(self.store)
        selection.select_household(self.a)
        workflow = DesktopHouseholdBillingWorkflow(selection, ledger_for)
        charge = workflow.financial_form('2026-01', service_id=self.service)
        old_account = workflow.financial_form('2026-01', account_id=self.account)
        april_account = workflow.financial_form('2026-04', account_id=self.account)
        original = ledger.append_payment('2026-01', self.service, Decimal(10), '2026-01-10')
        self.conn.execute(
            'INSERT INTO household_terminal_settlements '
            '(household_id,month,service_id,closure_date,payload) VALUES (?,?,?,?,?)',
            (self.a, '2026-01', self.service, '2026-01-20', '{}'),
        )
        self.conn.commit()
        with self.assertRaises(HouseholdError):
            ledger.append_payment('2026-01', self.service, Decimal(1), '2026-01-25')
        today = date(2026, 4, 12)
        closed = 'Облік за рахунком завершено. '
        for form, paid_date, text in (
            (charge, '2026-01-24',
             closed + 'Записати оплату можна з наступного місяця та лише сьогоднішньою датою.'),
            (old_account, '2026-04-12',
             closed + 'Вкажіть розрахунковий період, що відповідає місяцю оплати.'),
            (april_account, '2026-04-11',
             closed + 'Записати оплату можна з наступного місяця та лише сьогоднішньою датою.'),
            (replace(charge, service_id='secret'), '2026-04-12', 'Некоректні або неповні фінансові дані оселі'),
        ):
            with self.subTest(form=form, paid_date=paid_date):
                with self.assertRaises(ValidationError) as refused:
                    workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(1), paid_date))
                self.assertEqual(text, command_error_message(refused.exception))

        payment = workflow.submit_financial(SubmitHouseholdFinancial(charge, 'payment', Decimal(40), '2026-04-12'))
        partial = ledger.get(self.account).periods[0]
        self.assertEqual(partial.outstanding_through_period, Decimal(73))
        self.assertEqual(partial.balance_as_of_period, Decimal(-113))
        self.assertEqual(partial.recorded_payments, Decimal(10))
        account_payment = ledger.append_account_payment(self.account, '2026-04', Decimal(73), '2026-04-12')
        reloaded = ledger_for(self.a)
        self.assertEqual(reloaded.get(self.account).balance, Decimal(0))
        facts = {fact.fact_id: fact for fact in list_payments(reloaded, self.account)}
        self.assertEqual(facts[original].month, '2026-01')
        self.assertEqual(facts[payment].month, '2026-04')
        self.assertEqual(facts[payment].source_month, '2026-01')
        self.assertEqual(facts[payment].service_id, self.service)
        self.assertIsNone(facts[account_payment].source_month)
        workflow.submit_financial(SubmitHouseholdFinancial(charge, 'reverse_payment', fact_id=payment, reason='Undo'))
        self.assertEqual(reloaded.get(self.account).balance, Decimal(-40))
        self.assertEqual(reloaded.get(self.account).periods[0].balance_as_of_period, Decimal(-113))

        self.other.append_payment('2026-01', self.services[self.b].service_id, Decimal(20), '2026-01-10')
        self.assertEqual(self.other.get(self.accounts[self.b].account_id).balance, Decimal(-67))

    def test_sibling_charge_uses_frozen_closed_account_and_paid_month(self):
        sibling = self.add_service(self.a, 'a', 'Hot water')
        self.save(self.a, '2026-02', '120')
        self.conn.execute(
            'INSERT INTO household_terminal_settlements '
            '(household_id,month,service_id,closure_date,payload) VALUES (?,?,?,?,?)',
            (self.a, '2026-01', self.service, '2026-01-20', '{}'),
        )
        self.conn.commit()
        ledger = HouseholdLedger(self.store, self.a, clock=lambda: date(2026, 4, 12))
        self.store.assign_service(
            self.a, sibling.service_id, '2026-03',
            self.store.create_account(self.a, 'New account').account_id,
            self.plan.plan_id, expected_revision=0,
        )

        with self.assertRaises(HouseholdError):
            ledger.append_payment('2026-02', sibling.service_id, Decimal(10), '2026-02-28')
        fact_id = ledger.append_payment('2026-02', sibling.service_id, Decimal(10), '2026-04-12')
        fact, = list_payments(ledger, self.account)
        self.assertEqual((fact.fact_id, fact.month, fact.source_month, fact.service_id),
                         (fact_id, '2026-04', '2026-02', sibling.service_id))

    def test_late_charge_payment_matches_effective_month_alternative(self):
        self.ledger.update_billed('2026-01', self.service, Decimal(90))
        self.save(self.a, '2026-04', '120')
        self.ledger.update_billed('2026-04', self.service, Decimal(90))
        self.conn.execute(
            'INSERT INTO household_terminal_settlements VALUES (?,?,?,?,?)',
            (self.a, '2026-01', self.service, '2026-01-31', '{}'),
        )
        self.conn.commit()
        ledger = HouseholdLedger(self.store, self.a, clock=lambda: date(2026, 4, 30))
        for by_charge in (False, True):
            with self.subTest(by_charge=by_charge):
                fact = (ledger.append_payment('2026-01', self.service, Decimal(90), '2026-04-30')
                        if by_charge else ledger.append_account_payment(
                            self.account, '2026-04', Decimal(90), '2026-04-30',
                        ))
                settlement = ledger.get(self.account)
                self.assertEqual(settlement.balance, Decimal(-123))
                self.assertEqual(settlement.periods[0].outstanding_through_period, Decimal(33))
                self.assertEqual(settlement.periods[0].balance_as_of_period, Decimal(-123))
                ledger.reverse_payment(self.account, fact, 'Undo')

    def test_effective_month_closure_survives_contiguous_resumption(self):
        self.store._desktop_clock = lambda: date(2026, 2, 15)
        disabled = disconnect_service(self.store, self.a, self.service, '2026-01', expected_revision=0)
        self.meters.resume(self.a, self.service, '2026-02', (), expected_revision=disabled.revision)
        ledger = HouseholdLedger(self.store, self.a, clock=lambda: date(2026, 4, 12))
        with self.assertRaisesRegex(HouseholdError, 'month after closure'):
            ledger.append_payment('2026-01', self.service, Decimal(1), '2026-01-31')
        with self.assertRaisesRegex(HouseholdError, 'month after closure'):
            ledger.append_account_payment(self.account, '2026-01', Decimal(1), '2026-01-31')
        ledger.append_payment('2026-01', self.service, Decimal(1), '2026-04-12')
        self.assertEqual(list_payments(ledger, self.account)[0].month, '2026-04')
