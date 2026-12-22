"""Retained authority and literal SQLite boundary oracles on synthetic data."""
import json
import sqlite3
import unittest
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from application.catalogue_storage import UtilityCatalogueCommand
from application.desktop.household_contract import SharedRateEdit
from application.household_storage import (
    HouseholdStreamInput,
    ServiceChange,
    UtilityAgreementChange,
    UtilityAgreementSetup,
)
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdAccount,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
)
from core.metering import ChannelValue
from core.metering_records import MeteringStorageError
from core.period_workflow import AmountUpdate, UtilityPeriodInput
from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan
from tests import test_utility_configuration_periods as fixtures


class UtilityConfigurationWorkflowTests(unittest.TestCase):
    conn: sqlite3.Connection
    store: SQLiteHouseholds
    meters: HouseholdMetering
    periods: HouseholdPeriods
    h: str
    provider: str
    account: HouseholdAccount
    service: HouseholdService

    setUp = fixtures.UtilityConfigurationPeriodTests.setUp
    plan = fixtures.UtilityConfigurationPeriodTests.plan
    catalogue_meter = fixtures.UtilityConfigurationPeriodTests.catalogue_meter
    catalogue_water_setup = fixtures.UtilityConfigurationPeriodTests.catalogue_water_setup
    catalog = fixtures.UtilityConfigurationPeriodTests.catalog
    map_plan = fixtures.UtilityConfigurationPeriodTests.map_plan
    agreement = fixtures.UtilityConfigurationPeriodTests.agreement
    values = staticmethod(fixtures.UtilityConfigurationPeriodTests.values)
    install = fixtures.UtilityConfigurationPeriodTests.install
    save = fixtures.UtilityConfigurationPeriodTests.save
    save_period = fixtures.UtilityConfigurationPeriodTests.save_period

    def rows(self):
        return {r[0]: tuple(tuple(v) for v in self.conn.execute('SELECT * FROM "' + r[0] + '" ORDER BY rowid'))
                for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")}

    def change(self, month='2026-02', streams=('cold',)):
        bindings = tuple(MeasurementBinding(self.service.service_id, key, key, month,
                         tuple(MeterCapability(s, 'main', 'м³') for s in streams),
                         'single' if len(streams) == 1 else 'SUM') for key in ('supply', 'drainage'))
        return UtilityAgreementChange(self.h, self.service.service_id, month, self.account.account_id, 'water-plan', 'offer', bindings)

    def test_direct_setup_rejects_legacy_fixed_and_quantity_tariffs_atomically(self):
        for preset in ('garbage', 'gas_dist'):
            with self.subTest(preset=preset):
                plan = self.store.create_plan(preset, 'Legacy', self.provider)
                # A populated offering reference alone is insufficient authority.
                self.conn.execute("UPDATE utility_plan_metadata SET service_type_id='water-type',offering_id='offer' WHERE plan_id=?", (plan.plan_id,))
                self.conn.commit()
                before = self.rows()
                with self.assertRaisesRegex(HouseholdError, 'compatible|Quantity configuration'):
                    self.store.configure_utility(UtilityAgreementSetup(self.h, 'water-type', 'offer', plan.plan_id,
                        self.account.account_id, '2026-02', 'Invalid legacy setup', ()))
                self.assertEqual(before, self.rows())
        created = self.store.configure_utility(UtilityAgreementSetup(self.h, 'water-type', 'offer', 'water-plan',
            self.account.account_id, '2026-02', 'Valid direct setup', self.change().bindings))
        self.assertEqual(('explicit',), tuple(self.conn.execute('SELECT origin FROM utility_agreements WHERE service_id=?', (created.service_id,)).fetchone()))

    def test_preparation_is_read_only_and_creation_replay_is_rejected(self):
        setup = UtilityAgreementSetup(self.h, 'water-type', 'offer', 'water-plan', self.account.account_id, '2026-02', 'Second', self.change().bindings)
        before = self.rows()
        expected = self.store.prepare_utility(setup)
        self.assertEqual(before, self.rows())
        created = self.store.commit_utility(expected)
        rows = tuple(self.conn.execute('SELECT DISTINCT service_id FROM utility_measurement_bindings WHERE service_id=?', (created.service_id,)))
        self.assertEqual([(created.service_id,)], [tuple(r) for r in rows])
        after = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.commit_utility(expected)
        self.assertEqual(after, self.rows())

    def test_catalogue_setup_rejects_partial_overlap_atomically(self):
        setup = self.catalogue_water_setup(drainage=('catalogue-cold', 'catalogue-hot'))
        before = self.rows()
        with self.assertRaisesRegex(HouseholdError, 'ті самі лічильники'):
            self.store.configure_utility(setup)
        self.assertEqual(before, self.rows())

    def test_direct_setup_respects_saved_boundary(self):
        self.install()
        self.save('2026-01', {'cold': '103', 'hot': '104'})
        for month in ('2025-12', '2026-01'):
            before = self.rows()
            with self.assertRaises(HouseholdError):
                self.store.configure_utility(UtilityAgreementSetup(self.h, 'water-type', 'offer', 'water-plan', self.account.account_id, month, 'New', self.change(month).bindings))
            self.assertEqual(before, self.rows())
        self.store.configure_utility(UtilityAgreementSetup(self.h, 'water-type', 'offer', 'water-plan', self.account.account_id, '2026-02', 'Future', self.change().bindings))

    def test_direct_setup_rejects_activated_source_and_accepts_migrated_source(self):
        setup = UtilityAgreementSetup(self.h, 'water-type', 'offer', 'water-plan', self.account.account_id, '2026-02', 'New', self.change().bindings)
        self.conn.execute("INSERT INTO metering_activations VALUES ('cold',?,'2026-01','manual')", (self.h,))
        self.conn.commit()
        before = self.rows()
        with self.assertRaises(MeteringStorageError):
            self.store.configure_utility(setup)
        self.assertEqual(before, self.rows())
        self.conn.execute("INSERT INTO household_migration_runs VALUES ('migration','source','mapping','2026-01',1,'{}',0)")
        self.conn.execute("INSERT INTO household_migration_streams VALUES ('migration','cold',?,'2026-01')", (self.h,))
        self.conn.execute("UPDATE household_migration_runs SET completed=1 WHERE migration_id='migration'")
        self.conn.commit()
        self.store.configure_utility(setup)

    def test_offering_pair_collision_and_stale_preparation(self):
        duplicate = UtilityCatalogueCommand('create_offering', ProviderOffering('duplicate', self.provider, 'water-type'))
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.prepare_catalogue(duplicate)
        self.assertEqual(before, self.rows())
        self.store.create_service_type(ServiceType('other', 'Other', 'volume'))
        first = self.store.prepare_catalogue(UtilityCatalogueCommand('create_offering', ProviderOffering('first', self.provider, 'other')))
        second = self.store.prepare_catalogue(UtilityCatalogueCommand('create_offering', ProviderOffering('second', self.provider, 'other')))
        self.store.commit_catalogue(first)
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.commit_catalogue(second)
        self.assertEqual(before, self.rows())

    def test_dated_edit_noop_and_same_month_replacement(self):
        command = self.change()
        first = self.store.commit_utility(self.store.prepare_utility(command))
        self.assertEqual(1, first.revision)
        before = self.rows()
        self.assertEqual(1, self.store.commit_utility(self.store.prepare_utility(command)).revision)
        self.assertEqual(before, self.rows())
        changed = self.change(streams=('hot',))
        self.assertEqual(2, self.store.commit_utility(self.store.prepare_utility(changed)).revision)
        literal = tuple(tuple(r) for r in self.conn.execute('SELECT component_key,effective_month,stream_id FROM utility_source_terms WHERE service_id=? ORDER BY component_key,effective_month,stream_id', (self.service.service_id,)))
        self.assertEqual((('drainage', '2026-01', 'cold'), ('drainage', '2026-01', 'hot'), ('drainage', '2026-02', 'hot'), ('supply', '2026-01', 'cold'), ('supply', '2026-02', 'hot')), literal)
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_component_bindings WHERE service_id=?', (self.service.service_id,)).fetchone()[0])

    def test_changed_command_and_selected_rows_reject_without_write(self):
        command = self.change()
        expected = self.store.prepare_utility(command)
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.commit_utility(replace(expected, command=self.change(streams=('hot',))))
        self.assertEqual(before, self.rows())
        mutations = (
            ("UPDATE metering_suppliers SET name=name||'x' WHERE supplier_id=?", (self.provider,)),
            ("UPDATE household_accounts SET title=title||'x' WHERE account_id=?", (self.account.account_id,)),
            ("UPDATE utility_meter_metadata SET revision=revision+1 WHERE stream_id='cold'", ()),
            ("UPDATE utility_plan_roles SET title=title||'x' WHERE plan_id='water-plan'", ()),
        )
        for sql, params in mutations:
            expected = self.store.prepare_utility(command)
            self.conn.execute(sql, params)
            self.conn.commit()
            before = self.rows()
            with self.assertRaises(HouseholdError):
                self.store.commit_utility(expected)
            self.assertEqual(before, self.rows())

    def test_saved_month_and_future_interval_are_preserved(self):
        self.install()
        self.save('2026-01', {'cold': '103', 'hot': '104'})
        old = tuple(tuple(r) for r in self.conn.execute('SELECT * FROM household_charge_provenance'))
        self.store.commit_utility(self.store.prepare_utility(self.change()))
        self.assertEqual(old, tuple(tuple(r) for r in self.conn.execute('SELECT * FROM household_charge_provenance')))
        bindings = self.store.resolve_service(self.h, self.service.service_id, '2026-01').measurement_bindings
        assert bindings is not None
        self.assertEqual('cold', bindings[1].sources[0].stream_id)
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.prepare_utility(self.change('2026-01'))
        self.assertEqual(before, self.rows())

    def test_binding_failure_rolls_back_every_row(self):
        expected = self.store.prepare_utility(self.change())
        before = self.rows()
        with patch('db_utility_configuration.write_measurement_boundary', side_effect=RuntimeError('injected')):
            with self.assertRaisesRegex(RuntimeError, 'injected'):
                self.store.commit_utility(expected)
        self.assertEqual(before, self.rows())
        self.assertEqual(1, self.store.commit_utility(expected).revision)

    def test_catalogue_retained_revision_and_immutable_kind(self):
        command = UtilityCatalogueCommand('create_type', ServiceType('new', 'Duplicate label', 'volume'))
        before = self.rows()
        expected = self.store.prepare_catalogue(command)
        self.assertEqual(before, self.rows())
        self.store.commit_catalogue(expected)
        with self.assertRaises(HouseholdError):
            self.store.commit_catalogue(expected)
        update = UtilityCatalogueCommand('update_type', ServiceType('new', 'Renamed', 'volume'))
        expected = self.store.prepare_catalogue(update)
        result = self.store.commit_catalogue(expected)
        assert isinstance(result, ServiceType)
        self.assertEqual(('Renamed', 1), (result.title, result.revision))
        with self.assertRaises(HouseholdError):
            self.store.prepare_catalogue(UtilityCatalogueCommand('update_type', ServiceType('new', 'Renamed', 'energy', 1)))
        self.assertEqual(['water-plan'], [p.plan_id for p in self.store.list_utility_plans('offer')])
        self.assertEqual((), self.store.list_utility_plans('foreign'))

    def desktop(self):
        return build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 15))

    def test_global_catalogue_and_shared_plan_routes_preserve_context_authority(self):
        desktop = self.desktop()
        self.assertIsNone(desktop.context.household_id)
        provider = desktop.create_provider('Duplicate label')
        self.assertEqual(provider, next(supplier for supplier in desktop.list_suppliers()
                                        if supplier.supplier_id == provider.supplier_id))
        suppliers = desktop.list_suppliers()
        with self.assertRaisesRegex(HouseholdError, 'Select a household'):
            desktop.create_supplier(desktop.context, 'Rejected supplier')
        self.assertEqual(suppliers, desktop.list_suppliers())
        created = desktop.submit_catalogue(desktop.catalogue_form(UtilityCatalogueCommand('create_type', ServiceType('global', 'Duplicate label', 'none'))))
        assert isinstance(created, ServiceType)
        self.assertEqual('global', created.service_type_id)
        offering = ProviderOffering('global-offer', provider.supplier_id, 'global')
        desktop.submit_catalogue(desktop.catalogue_form(UtilityCatalogueCommand('create_offering', offering)))
        plan = TariffPlan('global-plan', 'global-offer', 'Duplicate label', (TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal('5')),)),))
        desktop.submit_catalogue(desktop.catalogue_form(UtilityCatalogueCommand('create_plan', plan)))
        before = self.rows()
        self.assertEqual(['global-offer'], [o.offering_id for o in desktop.list_provider_offerings(provider.supplier_id, 'global')])
        self.assertEqual(['global-plan'], [p.plan_id for p in desktop.list_utility_plans('global-offer')])
        self.assertTrue(any(t.service_type_id == 'global' for t in desktop.list_service_types()))
        form = desktop.plan_form('global-plan')
        self.assertEqual(before, self.rows())
        preview = desktop.preview_plan(form, (SharedRateEdit('fee', '2026-03-01', Decimal('6')),))
        desktop.cancel_plan(preview)
        self.assertEqual(before, self.rows())
        with self.assertRaises(HouseholdError):
            desktop.confirm_plan(preview)
        preview = desktop.preview_plan(form, (SharedRateEdit('fee', '2026-03-01', Decimal('6')),))
        self.assertEqual(1, desktop.confirm_plan(preview).revision)
        with self.assertRaises(HouseholdError):
            desktop.confirm_plan(preview)
        copied = desktop.copy_plan(desktop.plan_form('global-plan'), 'Copied')
        self.assertEqual('utility:global', copied.structure_signature)
        stale = desktop.plan_form('global-plan')
        desktop.select_household(self.h)
        with self.assertRaises(HouseholdError):
            desktop.copy_plan(stale, 'Stale')
        supplier = desktop.create_supplier(desktop.context, 'Accounts supplier')
        self.assertEqual(supplier, next(record for record in self.desktop().list_suppliers()
                                        if record.supplier_id == supplier.supplier_id))

    def test_public_command_context_and_reopened_literal_boundaries(self):
        now = [datetime(2026, 2, 15)]
        desktop = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        desktop.select_household(self.h)
        setup = self.catalogue_water_setup(month='2026-02')
        before = self.rows()
        form = desktop.utility_form(setup)
        self.assertEqual(before, self.rows())
        desktop.enter_household_management()
        with self.assertRaises(HouseholdError):
            desktop.submit_utility(form)
        desktop.select_household(self.h)
        service = desktop.submit_utility(desktop.utility_form(setup))
        self.assertIsNone(self.store.resolve_service(self.h, service.service_id, '2026-02').assignment.submission_supplier_account_id)
        personal = self.store.create_supplier_account(self.h, self.provider, 'Readings only')
        self.store.commit_service(self.store.prepare_service(ServiceChange(
            self.h, service.service_id, self.provider, self.account.account_id, 'metered', '2026-02',
            setup.plan_id, submission_supplier_account_id=personal.supplier_account_id,
            bindings=tuple(replace(b, agreement_id=service.service_id) for b in setup.bindings),
        )))
        command = UtilityAgreementChange(
            self.h, service.service_id, '2026-03', self.account.account_id, setup.plan_id, 'offer',
            tuple(replace(b, agreement_id=service.service_id, effective_month='2026-03',
                          sources=(MeterCapability('catalogue-hot', '1', 'м³'),)) for b in setup.bindings),
        )
        now[0] = datetime(2026, 3, 15)
        retained = desktop.utility_form(command)
        now[0] = datetime(2026, 2, 15)
        with self.assertRaisesRegex(HouseholdError, 'поточний'):
            desktop.utility_form(command)
        with self.assertRaisesRegex(HouseholdError, 'поточний'):
            desktop.submit_utility(retained)
        now[0] = datetime(2026, 3, 15)
        desktop.submit_utility(retained)
        reopened = SQLiteHouseholds(self.store.connection_factory)
        resolved = reopened.resolve_service(self.h, service.service_id, '2026-03')
        self.assertEqual(personal.supplier_account_id, resolved.assignment.submission_supplier_account_id)
        bindings = resolved.measurement_bindings
        assert bindings is not None
        self.assertEqual({'catalogue-hot'}, {s.stream_id for b in bindings for s in b.sources})
        literal = tuple(tuple(r) for r in self.conn.execute('SELECT effective_month,offering_id,account_id,plan_id FROM utility_assignment_metadata WHERE service_id=?', (service.service_id,)))
        self.assertEqual((('2026-02', None, self.account.account_id, setup.plan_id),), literal)

    def test_source_departure_closes_once_and_shared_consumer_keeps_open(self):
        self.plan('shared', [('cold', '1', ('cold',))])
        second = self.agreement('shared', [('cold', ('cold',))])
        self.install()
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.store.commit_utility(self.store.prepare_utility(self.change(streams=('hot',))))
        self.assertIsNone(self.conn.execute("SELECT closing_month FROM metering_episodes WHERE stream_id='cold'").fetchone()[0])
        command = UtilityAgreementChange(self.h, second.service_id, '2026-02', self.account.account_id, 'shared', 'offer',
                    (MeasurementBinding(second.service_id, 'cold', 'cold', '2026-02', (MeterCapability('hot', 'main', 'м³'),)),))
        expected = self.store.prepare_utility(command)
        before = self.rows()
        from adapters.sqlite_households.collection import close_dormant_stream
        def failed(*args):
            close_dormant_stream(*args)
            raise RuntimeError('after close')
        with patch('adapters.sqlite_households.legacy_configuration.close_dormant_stream', side_effect=failed):
            with self.assertRaisesRegex(RuntimeError, 'after close'):
                self.store.commit_utility(expected)
        self.assertEqual(before, self.rows())
        self.store.commit_utility(expected)
        self.assertEqual('2026-01', self.conn.execute("SELECT closing_month FROM metering_episodes WHERE stream_id='cold'").fetchone()[0])
        before = self.rows()
        self.store.commit_utility(self.store.prepare_utility(command))
        self.assertEqual(before, self.rows())

    def test_missing_final_endpoints_defer_and_arrival_never_installs(self):
        self.install()
        self.store.commit_utility(self.store.prepare_utility(self.change(streams=('unused',))))
        self.assertIsNone(self.conn.execute("SELECT closing_month FROM metering_episodes WHERE stream_id='cold'").fetchone()[0])
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM metering_episodes WHERE stream_id='unused'").fetchone()[0])
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.assertEqual('2026-01', self.conn.execute("SELECT closing_month FROM metering_episodes WHERE stream_id='cold'").fetchone()[0])
        self.meters.commit(self.meters.prepare(self.h, 'unused', 'install'), self.values('0'))
        before = self.rows()
        with self.assertRaisesRegex(HouseholdError, 'endpoints required'):
            self.save('2026-02')
        self.assertEqual(before, self.rows())
        old = tuple(tuple(r) for r in self.conn.execute("SELECT * FROM household_charge_provenance WHERE month='2026-01'"))
        self.periods = HouseholdPeriods(SQLiteHouseholds(self.store.connection_factory))
        self.assertEqual(Decimal('9'), self.save('2026-02', {'unused': '1'}).charges[0].calculated)
        self.assertEqual(1, self.conn.execute("SELECT count(*) FROM metering_episodes WHERE stream_id='unused'").fetchone()[0])
        self.assertEqual(old, tuple(tuple(r) for r in self.conn.execute("SELECT * FROM household_charge_provenance WHERE month='2026-01'")))

    def test_sum_missing_target_endpoint_rolls_back_other_endpoint_even_when_billed(self):
        self.meters.commit(self.meters.prepare(self.h, 'cold', 'install'), self.values('100'))
        self.meters.commit(self.meters.prepare(self.h, 'hot', 'install'), self.values('100'))
        editor = self.periods.editor(self.h, '2026-02')
        episode = self.conn.execute("SELECT episode_id FROM metering_episodes WHERE stream_id='cold'").fetchone()[0]
        before = self.rows()
        with self.assertRaisesRegex(HouseholdError, 'endpoints required'):
            self.save_period(editor, (UtilityPeriodInput(self.service.service_id, billed=AmountUpdate(Decimal('42'))),),
                              (HouseholdStreamInput('cold', episode, self.values('105')),))
        self.assertEqual(before, self.rows())

    def test_future_and_earlier_closed_episodes_do_not_cover_selected_month(self):
        def values(value):
            return (ChannelValue('1', Decimal(value)),)

        for opening, closing in (('2026-03', None), ('2026-01', '2026-01')):
            with self.subTest(opening=opening, closing=closing):
                self.setUp()
                setup = self.catalogue_water_setup()
                service = self.store.configure_utility(setup)
                hot_service = self.store.configure_utility(replace(setup, bindings=tuple(
                    replace(binding, sources=(MeterCapability('catalogue-hot', '1', 'м³'),))
                    for binding in setup.bindings
                )))
                self.store.disconnect_service(self.h, self.service.service_id, '2026-01', expected_revision=0)
                hot = self.meters.commit(self.meters.prepare(self.h, 'catalogue-hot', 'install'), values('100'))
                cold_clock = self.meters if closing else HouseholdMetering(self.store, lambda: date(2026, 4, 15))
                cold = cold_clock.commit(cold_clock.prepare(self.h, 'catalogue-cold', 'install'), values('100'))
                if closing:
                    cold = cold_clock.commit(cold_clock.prepare(self.h, 'catalogue-cold', 'remove'), values('110'))
                cold_episode, = cold.episodes
                self.assertEqual(opening, cold_episode.opening.month)
                self.assertEqual(closing, cold_episode.closing.month if cold_episode.closing else None)
                hot_episode, = hot.episodes
                editor = self.periods.editor(self.h, '2026-02')
                saved = self.save_period(
                    editor, (UtilityPeriodInput(service.service_id), UtilityPeriodInput(hot_service.service_id)), (
                        HouseholdStreamInput('catalogue-hot', hot_episode.episode_id, values('110'), '2026-02'),
                    ),
                )
                charges = {charge.service_id: charge for charge in saved.charges}
                charge = charges[service.service_id]
                self.assertIsNone(charge.calculated)
                self.assertEqual(Decimal('50'), charges[hot_service.service_id].calculated)
                self.assertEqual({'supply': None, 'drainage': None}, {
                    quantity['key']: quantity['value'] for quantity in json.loads(charge.provenance)['metered_quantities']
                })
                self.assertEqual(cold, next(s for s in self.meters.list_streams(self.h) if s.stream.stream_id == 'catalogue-cold'))

    def test_legacy_source_only_edit_requires_opening_without_resolving_provider(self):
        self.install()
        account = self.store.create_account(self.h, 'Unresolved')
        plan = self.store.create_plan('water', 'Legacy', rates={key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        legacy = self.store.create_service(self.h, 'water', 'Legacy', '2026-01', account.account_id, plan.plan_id,
                                           bindings=(('supply', 'cold', 'main'), ('drainage', 'cold', 'main')))
        command = UtilityAgreementChange(self.h, legacy.service_id, '2026-02', account.account_id, plan.plan_id, None,
                    tuple(MeasurementBinding(legacy.service_id, key, 'main', '2026-02', (MeterCapability('unused', 'main', 'м³'),)) for key in ('supply', 'drainage')))
        self.store.commit_utility(self.store.prepare_utility(command))
        resolved = self.store.resolve_service(self.h, legacy.service_id, '2026-02')
        assert resolved.plan is not None
        self.assertIsNone(resolved.plan.supplier_id)
        editor = self.periods.editor(self.h, '2026-02')
        readings = tuple(
            HouseholdStreamInput(stream.stream.stream_id, stream.episodes[0].episode_id, self.values('110'))
            for stream in editor.streams if stream.stream.stream_id in ('cold', 'hot')
        )
        before = self.rows()
        with self.assertRaisesRegex(HouseholdError, 'opening'):
            self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)
        self.assertEqual(before, self.rows())

    def test_later_assignment_bounds_change_before_unaffected_saved_month(self):
        self.plan('fixed', [('fee', '4', ())])
        fixed = replace(self.change('2026-04'), plan_id='fixed', bindings=())
        self.store.commit_utility(self.store.prepare_utility(fixed))
        self.save('2026-04')
        self.store.commit_utility(self.store.prepare_utility(self.change('2026-02', ('hot',))))
        before = self.rows()
        self.store.prepare_utility(self.change('2026-03', ('unused',)))
        self.assertEqual(before, self.rows())
        resolved = self.store.resolve_service(self.h, self.service.service_id, '2026-04')
        assert resolved.plan is not None
        self.assertEqual('fixed', resolved.plan.plan_id)

    def test_saved_future_state_rejects_source_edits(self):
        self.install()
        for month in ('2026-01', '2026-02', '2026-03'):
            self.save(month, {'cold': '105', 'hot': '103'})
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.store.prepare_utility(self.change('2026-02', ('hot',)))
        self.assertEqual(before, self.rows())

class NamedMeterCreationTests(UtilityConfigurationWorkflowTests):
    def command(self, identity='named', count=1, **changes):
        from application.household_storage import HouseholdMeterCreation
        from core.metering import MeasurementChannel, MeasurementStream
        command = HouseholdMeterCreation(MeasurementStream(identity, self.h, tuple(MeasurementChannel(str(i), 'Register ' + str(i), 'м³') for i in range(count))), 'water-type', 'Kitchen')
        return replace(command, **changes)

    def test_independent_creation_literal_rows_reopen_and_preserved_legacy(self):
        import db_utility_configuration as configuration
        from adapters.household_metering import HouseholdMetering
        for count in (1, 2, 3):
            command = self.command('named-' + str(count), count)
            before = self.rows()
            preparation = self.meters.prepare_creation(command)
            self.assertEqual(before, self.rows())
            created = self.meters.commit_creation(preparation)
            identity = command.stream.stream_id
            self.assertEqual((identity, self.h, None, 'Kitchen', 'explicit', 0), tuple(self.conn.execute('SELECT * FROM utility_meter_metadata WHERE stream_id=?', (identity,)).fetchone()))
            self.assertEqual(tuple((identity, str(i), 'Register ' + str(i), 'м³', i) for i in range(count)), tuple(tuple(r) for r in self.conn.execute('SELECT * FROM metering_channels WHERE stream_id=? ORDER BY sort_order', (identity,))))
            self.assertEqual(tuple((identity, str(i), 'м³') for i in range(count)), tuple(tuple(r) for r in self.conn.execute('SELECT * FROM utility_meter_capabilities WHERE stream_id=? ORDER BY channel_id', (identity,))))
            for table in ('metering_episodes', 'household_stream_collection', 'utility_source_terms'):
                self.assertEqual(0, self.conn.execute(f'SELECT count(*) FROM {table} WHERE stream_id=?', (identity,)).fetchone()[0])
            for table in ('household_charges', 'household_payments', 'utility_agreements', 'utility_connections'):
                self.assertEqual(before[table], self.rows()[table])
            self.assertEqual(created, next(m for m in HouseholdMetering(self.store).list_meters(self.h) if m.snapshot.stream.stream_id == identity))
            stable = self.rows()
            with self.assertRaises(HouseholdError):
                self.meters.commit_creation(preparation)
            self.assertEqual(stable, self.rows())
            with self.store.transaction(write=True) as conn:
                configuration.sync_stream(conn, identity)
            self.assertEqual(stable, self.rows())
        self.assertEqual(('cold', 'hot', 'unused', 'named-1', 'named-2', 'named-3'), tuple(m.snapshot.stream.stream_id for m in self.meters.list_meters(self.h)))

    def test_creation_authority_validation_freshness_and_rollback(self):
        from core.metering import MeasurementChannel
        command = self.command()
        invalid = (replace(command, name=' '), replace(command, stream=replace(command.stream, household_id='absent')), replace(command, stream=replace(command.stream, channels=())), replace(command, stream=replace(command.stream, channels=(MeasurementChannel('x', '', 'м³'),))), replace(command, stream=replace(command.stream, channels=command.stream.channels * 2)))
        for candidate in invalid:
            before = self.rows()
            with self.assertRaises(ValueError):
                self.meters.prepare_creation(candidate)
            self.assertEqual(before, self.rows())
        retained = self.meters.prepare_creation(command)
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.meters.commit_creation(replace(retained, command=replace(command, name='Changed')))
        self.assertEqual(before, self.rows())
        original = self.meters._meter
        with patch.object(self.meters, '_meter', side_effect=RuntimeError('after metadata')):
            with self.assertRaises(RuntimeError):
                self.meters.commit_creation(retained)
        self.assertEqual(before, self.rows())
        with patch.object(self.meters.meters, '_create_stream', side_effect=lambda conn, stream, **kwargs: (self.meters.meters.__class__._create_stream(conn, stream, **kwargs), (_ for _ in ()).throw(RuntimeError('after physical')))):
            with self.assertRaises(RuntimeError):
                self.meters.commit_creation(retained)
        self.assertEqual(before, self.rows())
        self.assertEqual('Kitchen', original(self.conn, self.meters.commit_creation(retained).snapshot).name)
        retained = self.meters.prepare_creation(self.command('stale'))
        self.conn.execute("UPDATE utility_service_types SET title='Renamed' WHERE service_type_id='water-type'")
        self.conn.commit()
        self.assertEqual('stale', self.meters.commit_creation(retained).snapshot.stream.stream_id)

    def test_named_meter_public_form_selection_and_literal_binding_save(self):
        from core.metering import MeasurementChannel
        self.install()
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        saved_facts = {table: self.rows()[table] for table in ('household_charges', 'household_charge_provenance', 'household_payments')}
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 15))
        workflow.select_household(self.h)
        form = workflow.meter_creation_form('water-type', 'Kitchen', (MeasurementChannel('main', 'Custom register', 'м³'),))
        before = self.rows()
        workflow.enter_household_management()
        workflow.select_household(self.h)
        with self.assertRaises(HouseholdError):
            workflow.submit_meter_creation(form)
        # Selection persistence is expected; the meter command itself has no effect.
        self.assertEqual(before['metering_streams'], self.rows()['metering_streams'])
        form = workflow.meter_creation_form('water-type', 'Kitchen', (MeasurementChannel('main', 'Custom register', 'м³'),))
        meter = workflow.submit_meter_creation(form)
        identity = meter.snapshot.stream.stream_id
        self.assertEqual('Kitchen', self.conn.execute('SELECT name FROM utility_meter_metadata WHERE stream_id=?', (identity,)).fetchone()[0])
        bindings = tuple(MeasurementBinding(self.service.service_id, key, key, '2026-02', (MeterCapability(identity, 'main', 'м³'),), 'single') for key in ('supply', 'drainage'))
        workflow.submit_utility(workflow.utility_form(UtilityAgreementChange(self.h, self.service.service_id, '2026-02', self.account.account_id, 'water-plan', 'offer', bindings)))
        installed = workflow.submit_meter(workflow.meter_form(identity, 'install'), self.values('10'))
        result = self.save_period(self.periods.editor(self.h, '2026-02'), (UtilityPeriodInput(self.service.service_id),), (HouseholdStreamInput(identity, installed.episodes[0].episode_id, self.values('15')),))
        self.assertEqual(Decimal('29'), result.charges[0].calculated)
        for table, facts in saved_facts.items():
            self.assertEqual(facts, tuple(row for row in self.rows()[table] if row in facts))

    def test_independent_household_type_archive_collisions_and_read_corruption(self):
        from core.metering import MeasurementChannel
        empty = self.store.create_household('Empty').household_id
        self.store.create_service_type(ServiceType('custom-volume', 'Custom volume', 'volume'))
        for type_id, count in (('custom-volume', 1), ('electricity', 2), ('custom-volume', 3)):
            command = self.command('empty-' + str(count), count, service_type_id=type_id)
            command = replace(command, stream=replace(command.stream, household_id=empty))
            self.meters.commit_creation(self.meters.prepare_creation(command))
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_services WHERE household_id=?', (empty,)).fetchone()[0])
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_accounts WHERE household_id=?', (empty,)).fetchone()[0])
        self.conn.execute("UPDATE utility_service_types SET archived=1 WHERE service_type_id='custom-volume'")
        self.conn.commit()
        self.assertEqual(3, len(self.meters.list_meters(empty)))
        self.meters.prepare_creation(self.command(service_type_id='custom-volume'))
        self.meters.prepare_creation(self.command(service_type_id='waste'))
        mutations = (
            "UPDATE utility_meter_metadata SET household_id='foreign' WHERE stream_id='empty-1'",
            "UPDATE utility_meter_metadata SET service_type_id='missing' WHERE stream_id='empty-1'",
            "UPDATE utility_meter_metadata SET name=' ' WHERE stream_id='empty-1'",
            "UPDATE utility_meter_metadata SET revision=-1 WHERE stream_id='empty-1'",
            "DELETE FROM utility_meter_capabilities WHERE stream_id='empty-1'",
            "UPDATE utility_meter_capabilities SET unit='wrong' WHERE stream_id='empty-1'",
        )
        self.conn.execute('PRAGMA foreign_keys=OFF')
        metadata = tuple(self.conn.execute("SELECT * FROM utility_meter_metadata WHERE stream_id='empty-1'").fetchone())
        capability = tuple(self.conn.execute("SELECT * FROM utility_meter_capabilities WHERE stream_id='empty-1'").fetchone())
        for mutation in mutations:
            self.conn.execute('PRAGMA foreign_keys=OFF')
            self.conn.execute(mutation)
            self.conn.commit()
            before = self.rows()
            with self.assertRaises(HouseholdError):
                self.meters.list_meters(empty)
            self.assertEqual(before, self.rows())
            self.conn.execute("DELETE FROM utility_meter_capabilities WHERE stream_id='empty-1'")
            self.conn.execute("DELETE FROM utility_meter_metadata WHERE stream_id='empty-1'")
            self.conn.execute('INSERT INTO utility_meter_metadata VALUES (?,?,?,?,?,?)', metadata)
            self.conn.execute('INSERT INTO utility_meter_capabilities VALUES (?,?,?)', capability)
            self.conn.commit()
        self.assertEqual('Register 0', self.meters.list_meters(empty)[0].snapshot.stream.channels[0].role)
        # Duplicate physical register identities and blank units never insert.
        command = self.command('bad')
        for channels in ((MeasurementChannel(' ', 'role', 'м³'),), (MeasurementChannel('x', 'role', ' '),)):
            with self.assertRaises(ValueError):
                self.meters.prepare_creation(replace(command, stream=replace(command.stream, channels=channels)))

    def test_creation_selected_row_freshness_and_unrelated_writes(self):
        for mutation in (
            "UPDATE metering_households SET name=name||'x' WHERE household_id=?",
        ):
            command = self.command('pending')
            retained = self.meters.prepare_creation(command)
            self.conn.execute('SAVEPOINT selected_mutation')
            self.conn.execute(mutation, (self.h if 'metering_households' in mutation else 'water-type',))
            # Commit freshness tests use persisted changes rather than nested transactions.
            self.conn.execute('RELEASE selected_mutation')
            before = self.rows()
            with self.assertRaises(HouseholdError):
                self.meters.commit_creation(retained)
            self.assertEqual(before, self.rows())
            if 'archived' in mutation:
                self.conn.execute("UPDATE utility_service_types SET archived=0 WHERE service_type_id='water-type'")
                self.conn.commit()
        retained = self.meters.prepare_creation(self.command('unrelated'))
        self.store.create_supplier('Unrelated')
        self.meters.commit_creation(self.meters.prepare_creation(self.command('other')))
        self.assertEqual('unrelated', self.meters.commit_creation(retained).snapshot.stream.stream_id)
        retained = self.meters.prepare_creation(self.command('occupied'))
        self.meters.create_stream(retained.command.stream)
        before = self.rows()
        with self.assertRaises(HouseholdError):
            self.meters.commit_creation(retained)
        self.assertEqual(before, self.rows())
