"""Exact shared-plan confirmation and immutable saved-input correction."""
import json
from datetime import date
from decimal import Decimal

from adapters.household_ledger import HouseholdLedger
from adapters.household_tariffs import HouseholdTariffs
from application.desktop.household_contract import SharedRateEdit
from application.desktop.household_workflow import DesktopHouseholdWorkflow
from application.desktop.settings_workflow import DesktopHouseholdSettingsWorkflow
from application.household_storage import HouseholdStreamInput
from core.households import HouseholdConflictError, HouseholdError
from core.service_presets import BUILT_IN_PRESETS
from tests.test_household_periods import HouseholdFixture


class HouseholdTariffTests(HouseholdFixture):
    def setUp(self):
        super().setUp()
        self.today = date(2026, 2, 15)
        self.tariffs = HouseholdTariffs(self.store, lambda: self.today)
        self.selection = DesktopHouseholdWorkflow(self.store)
        self.selection.select_household(self.a)
        self.workflow = DesktopHouseholdSettingsWorkflow(self.selection, self.store, self.tariffs)
        for household, stream, endpoint in ((self.a, 'a', '110'), (self.b, 'b', '107')):
            self.install(household, stream)
            self.save(household, '2026-01', endpoint)
        self.edits = (SharedRateEdit('supply', '2026-01-01', Decimal(20)),)

    def preview(self):
        return self.workflow.preview_plan(self.workflow.plan_form(self.plan.plan_id), self.edits)

    def snapshot(self, table):
        return tuple(tuple(r) for r in self.conn.execute('SELECT * FROM household_' + table + ' ORDER BY 1,2,3'))

    def test_save_only_preserves_all_saved_charges_but_future_pricing_is_shared(self):
        before = {t: self.snapshot(t) for t in ('charges', 'charge_lines', 'charge_inputs', 'charge_provenance')}
        preview = self.preview()
        self.assertEqual(set(preview.attached), {(self.a, self.services[self.a].service_id, 'A', 'Water'), (self.b, self.services[self.b].service_id, 'B', 'Water')})
        self.assertEqual(set(preview.eligible), {(self.a, '2026-01', self.services[self.a].service_id), (self.b, '2026-01', self.services[self.b].service_id)})
        self.workflow.confirm_plan(preview)
        self.assertEqual({t: self.snapshot(t) for t in before}, before)
        self.assertEqual(self.save(self.a, '2026-02', '120').charges[0].calculated, Decimal(223))
        self.assertEqual(self.save(self.b, '2026-02', '117').charges[0].calculated, Decimal(223))
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview)

    def test_correct_all_uses_saved_quantities_and_frozen_accounts(self):
        ledger = HouseholdLedger(self.store, self.a)
        ledger.append_payment('2026-01', self.services[self.a].service_id, Decimal(123), '2026-02-10')
        ledger.append_adjustment(self.accounts[self.a].account_id, '2026-01', Decimal(2), 'Correction')
        self.save(self.a, '2026-02', '130')
        new_account = self.store.create_account(self.a, 'New account')
        self.store.assign_service(self.a, self.services[self.a].service_id, '2026-03', new_account.account_id, self.plan.plan_id, expected_revision=0)
        before_a = self.periods.read(self.a, '2026-01').charges[0]
        before_current = self.periods.read(self.a, '2026-02')
        preserved = {t: self.snapshot(t) for t in ('payments', 'adjustments', 'payment_reversals', 'adjustment_reversals', 'charge_inputs')}
        preview = self.preview()
        self.workflow.confirm_plan(preview, True)
        after = self.periods.read(self.a, '2026-01').charges[0]
        self.assertEqual(after.calculated, Decimal(223))
        self.assertEqual(self.periods.read(self.b, '2026-01').charges[0].calculated, Decimal(157))
        self.assertEqual(after.account_id, before_a.account_id)
        old_provenance, new_provenance = json.loads(before_a.provenance), json.loads(after.provenance)
        old_provenance.pop('corrections')
        self.assertEqual(new_provenance.pop('corrections'), [{'plan_revision': 1, 'trusted_month': '2026-02'}])
        self.assertEqual(new_provenance, old_provenance)
        self.assertEqual(self.periods.read(self.a, '2026-02'), before_current)
        self.assertEqual({t: self.snapshot(t) for t in preserved}, preserved)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)

    def test_reading_corrections_use_saved_rates_in_both_orders(self):
        self.workflow.confirm_plan(self.preview())
        self.edits = (SharedRateEdit('supply', '2026-01-01', Decimal(30)),)
        old_rates = self.preview()

        def prepare():
            return self.periods.reading_editor(self.a, '2026-01', amend=True)

        def amend(editor, value):
            reading, = editor.saved_readings
            assert reading.episode_id is not None
            with self.reporting_clock(editor.month):
                return self.periods.amend(editor, (
                    HouseholdStreamInput('a', reading.episode_id, self.values(value)),
                ))

        original = prepare()
        self.assertEqual(Decimal(147), amend(original, '112').charges[0].calculated)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(old_rates, True)
        stale = prepare()
        self.workflow.confirm_plan(self.preview(), True)
        self.assertEqual(Decimal(387), self.periods.read(self.a, '2026-01').charges[0].calculated)
        with self.assertRaises(HouseholdConflictError):
            amend(stale, '115')
        corrected = amend(prepare(), '115').charges[0]
        self.assertEqual(Decimal(483), corrected.calculated)
        self.assertEqual([{'plan_revision': 2, 'trusted_month': '2026-02'}],
                         json.loads(corrected.provenance)['corrections'])
        self.assertEqual(corrected, amend(prepare(), '115').charges[0])

    def test_archiving_consumer_requires_new_preview_and_keeps_saved_charge(self):
        previous = self.preview()
        before = self.periods.read(self.b, '2026-01')
        service = self.services[self.b]
        self.store.set_activity(self.b, service.service_id, '2026-02', False, expected_revision=service.revision)
        self.store.archive_household(self.b)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(previous, True)
        self.assertEqual(self.store.get_plan(self.plan.plan_id).revision, 0)
        fresh = self.preview()
        self.assertEqual(fresh.attached, previous.attached)
        self.assertEqual(fresh.eligible, ((self.a, '2026-01', self.services[self.a].service_id),))
        self.workflow.confirm_plan(fresh, True)
        self.assertEqual(self.periods.read(self.a, '2026-01').charges[0].calculated, Decimal(223))
        self.assertEqual(self.periods.read(self.b, '2026-01'), before)

    def test_population_growth_revision_context_and_clock_invalidate_tokens(self):
        preview = self.preview()
        self.add_service(self.a, 'a', 'Another instance')
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        self.assertEqual(self.store.get_plan(self.plan.plan_id).revision, 0)
        preview = self.preview()
        HouseholdLedger(self.store, self.b).update_billed('2026-01', self.services[self.b].service_id, Decimal(90))
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        preview = self.preview()
        self.today = date(2026, 3, 1)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        self.today = date(2026, 2, 15)
        preview = self.preview()
        self.selection.select_household(self.b)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        self.assertEqual(self.store.get_plan(self.plan.plan_id).revision, 0)

    def test_late_failure_rolls_back_rate_all_charges_and_scope(self):
        preview = self.preview()
        tables = ('plans', 'plan_rates', 'charges', 'charge_lines', 'charge_provenance')
        before = {t: self.snapshot(t) for t in tables}
        # Reject the second corrected charge regardless of generated household IDs.
        self.conn.execute("CREATE TEMP TRIGGER fail_late BEFORE UPDATE OF calculated ON household_charges WHEN (SELECT count(*) FROM household_charges WHERE revision>0)=1 BEGIN SELECT RAISE(ABORT,'late correction'); END")
        with self.assertRaisesRegex(HouseholdError, 'late correction'):
            self.workflow.confirm_plan(preview, True)
        self.assertEqual({t: self.snapshot(t) for t in tables}, before)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
        self.assertFalse(self.conn.in_transaction)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        self.conn.execute('DROP TRIGGER fail_late')
        self.workflow.confirm_plan(self.preview(), True)
        self.assertEqual(self.periods.read(self.a, '2026-01').charges[0].calculated, Decimal(223))

    def test_copy_defaults_and_cancel_are_scoped_without_financial_facts(self):
        form = self.workflow.plan_form(self.plan.plan_id)
        copied = self.workflow.copy_plan(form, 'Independent')
        self.assertNotEqual(copied.plan_id, self.plan.plan_id)
        self.assertEqual(copied.components, self.store.get_plan(self.plan.plan_id).components)
        preview = self.preview()
        self.workflow.cancel_plan(preview)
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview)
        # Quantity defaults use a built-in quantity preset, separate from meters.
        preset = next(p for p in BUILT_IN_PRESETS.all() if any(c.charge_kind == 'quantity' for c in p.components))
        plan = self.store.create_plan(preset.key, 'Quantity plan')
        with self.assertRaises(HouseholdError):
            self.store.create_service(self.a, preset.key, 'Quantity', '2026-01', self.accounts[self.a].account_id, plan.plan_id)
        with self.assertRaises(HouseholdError):
            self.workflow.defaults_form(self.services[self.b].service_id)
        self.assertEqual(self.snapshot('payments'), ())

    def test_saved_ordinary_quantity_and_split_tariff_ignore_later_defaults(self):
        from core.catalog import TariffRateDefinition

        household = self.store.create_household('Quantity household').household_id
        account = self.store.create_account(household, 'Internal')
        preset = next(p for p in BUILT_IN_PRESETS.all() if any(c.charge_kind == 'quantity' for c in p.components))
        plan = self.store.create_plan(preset.key, 'Quantity', rates={c.key: (TariffRateDefinition('2025-01-01', Decimal(10)),) for c in preset.components})
        with self.assertRaises(HouseholdError):
            self.store.create_service(household, preset.key, 'Saved quantity', '2025-12', account.account_id, plan.plan_id)
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_periods WHERE household_id=?', (household,)).fetchone()[0])

    def test_rollover_during_write_rolls_back_and_invalid_edit_does_not_write(self):
        preview = self.preview()
        before = self.snapshot('plan_rates')
        clock_calls = 0

        def rollover():
            nonlocal clock_calls
            clock_calls += 1
            return date(2026, 2, 28) if clock_calls < 3 else date(2026, 3, 1)

        self.tariffs.clock = rollover
        with self.assertRaises(HouseholdConflictError):
            self.workflow.confirm_plan(preview, True)
        self.assertEqual(self.snapshot('plan_rates'), before)
        self.assertEqual(self.periods.read(self.a, '2026-01').charges[0].calculated, Decimal(123))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
        for edits in ((SharedRateEdit('supply', 'invalid', Decimal(2)),), (SharedRateEdit('foreign', '2026-01-01', Decimal(2)),), (SharedRateEdit('supply', '2026-01-01', Decimal('NaN')),)):
            with self.assertRaises(HouseholdError):
                self.workflow.preview_plan(self.workflow.plan_form(self.plan.plan_id), edits)
        self.assertEqual(self.snapshot('plan_rates'), before)
