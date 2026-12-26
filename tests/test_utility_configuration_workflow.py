"""Retained authority and literal SQLite boundary oracles on synthetic data."""
import json
import sqlite3
import unittest
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from application.desktop.household_contract import SharedRateEdit
from application.household_storage import (
    HouseholdStreamInput,
)
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdAccount,
    HouseholdError,
    HouseholdService,
    MeterCapability,
)
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
from core.metering_records import MeteringStorageError
from core.period_workflow import AmountUpdate, UtilityPeriodInput
from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan
from tests import test_utility_configuration_periods as fixtures
from tests.household_records import (
    add_named_meter,
    disconnect_service,
    list_streams,
)
from tests.legacy_services import (
    create_offered_plan,
    create_offered_service,
    create_provider_offering,
    create_service_type,
)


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

    def test_catalogue_setup_rejects_partial_overlap_atomically(self):
        setup = self.catalogue_water_setup(drainage=('catalogue-cold', 'catalogue-hot'))
        before = self.rows()
        with self.assertRaisesRegex(HouseholdError, 'ті самі лічильники'):
            create_offered_service(self.store, setup)
        self.assertEqual(before, self.rows())

    def test_setup_rejects_activated_source_and_accepts_migrated_source(self):
        setup = self.catalogue_water_setup(month='2026-02')
        self.conn.execute("INSERT INTO metering_activations VALUES ('catalogue-cold',?,'2026-01','manual')", (self.h,))
        self.conn.commit()
        before = self.rows()
        with self.assertRaises(MeteringStorageError):
            create_offered_service(self.store, setup)
        self.assertEqual(before, self.rows())
        self.conn.execute("INSERT INTO household_migration_runs VALUES ('migration','source','mapping','2026-01',1,'{}',0)")
        self.conn.execute("INSERT INTO household_migration_streams VALUES ('migration','catalogue-cold',?,'2026-01')", (self.h,))
        self.conn.execute("UPDATE household_migration_runs SET completed=1 WHERE migration_id='migration'")
        self.conn.commit()
        create_offered_service(self.store, setup)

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
        create_service_type(self.store, ServiceType('global', 'Duplicate label', 'none'))
        offering = ProviderOffering('global-offer', provider.supplier_id, 'global')
        create_provider_offering(self.store, offering)
        plan = TariffPlan('global-plan', 'global-offer', 'Duplicate label', (TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal('5')),)),))
        create_offered_plan(self.store, plan)
        before = self.rows()
        self.assertEqual(['global-offer'], [o.offering_id for o in desktop.list_provider_offerings(provider.supplier_id, 'global')])
        self.assertEqual(['global-plan'], [p.plan_id for p in desktop.list_utility_plans('global-offer')])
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
                service = create_offered_service(self.store, setup)
                hot_service = create_offered_service(self.store, replace(setup, bindings=tuple(
                    replace(binding, sources=(MeterCapability('catalogue-hot', '1', 'м³'),))
                    for binding in setup.bindings
                )))
                disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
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
                self.assertEqual(cold, next(s for s in list_streams(self.meters, self.h) if s.stream.stream_id == 'catalogue-cold'))

    def test_named_meters_reject_corrupted_records(self):
        empty = self.store.create_household('Empty').household_id
        for count in (1, 2, 3):
            channels = tuple(MeasurementChannel(str(index), f'Register {index}', 'м³') for index in range(count))
            add_named_meter(self.meters, MeasurementStream(f'empty-{count}', empty, channels), 'Kitchen')
        self.assertEqual(3, len(self.meters.list_meters(empty)))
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
