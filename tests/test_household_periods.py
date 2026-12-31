"""Independent synthetic month assertions through the household boundary."""
import json
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast
from unittest.mock import patch

import db_households
import db_metering
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.collection import prepare_terminal_settlement
from adapters.sqlite_households.saved_state import charge_write_scope
from application.desktop.household_workflow import DesktopHouseholdWorkflow
from application.household_storage import HouseholdStreamInput
from core.catalog import TariffRateDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    MeterGroup,
    match_meter_group,
    physical_meter,
)
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.period_workflow import AmountUpdate, UtilityPeriodInput
from core.services import PeriodUtility
from db_migrations import _create_schema
from tests.household_records import (
    create_stream,
    disconnect_service,
    list_payments,
    list_streams,
)
from tests.legacy_services import (
    OfferedService,
    create_offered_plan,
    create_offered_service,
    create_preset_service,
    create_provider_offering,
    create_service_type,
)
from tests.metering_store import MeterStore


def reporting_day(month):
    return (date.fromisoformat(month + '-01') + timedelta(days=31)).replace(day=15)


class HouseholdFixture(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        self.conn.execute("CREATE TABLE accounts(service_name TEXT PRIMARY KEY, account_number TEXT NOT NULL)")
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)

        @contextmanager
        def connection():
            yield self.conn
        self.store = SQLiteHouseholds(connection, desktop_clock=lambda: date(2026, 2, 15))
        self.periods = HouseholdPeriods(self.store)
        self.meters = HouseholdMetering(self.store, lambda: date(2026, 2, 15))
        self.a = self.store.create_household('A').household_id
        self.b = self.store.create_household('B').household_id
        supplier = self.store.create_supplier('Shared').supplier_id
        self.accounts = {}
        for household in (self.a, self.b):
            external = self.store.create_supplier_account(household, supplier, 'same text')
            self.accounts[household] = self.store.create_account(household, 'Financial', external.supplier_account_id)
        self.plan = self.store.create_plan('water', 'Shared', supplier, {key: (TariffRateDefinition('2026-01-01', Decimal(value)),) for key, value in [('supply', '10'), ('drainage', '2'), ('subscription', '3')]})
        self.services = {}
        for household, stream in ((self.a, 'a'), (self.b, 'b')):
            create_stream(self.meters, MeasurementStream(stream, household, (MeasurementChannel('main', 'main', 'м³'),)))
            self.services[household] = self.add_service(household, stream)

    def add_service(self, household, stream, title='Water'):
        return create_preset_service(self.store, household, 'water', title, '2026-01', self.accounts[household].account_id, self.plan.plan_id, bindings=(('supply', stream, 'main'), ('drainage', stream, 'main')))

    def map_utility_plan(self, plan_id, provider):
        from application.catalogue_storage import CatalogServiceCommand
        from core.service_catalogue import CatalogService

        catalog_id = plan_id + '-catalog'
        command = CatalogServiceCommand(CatalogService(catalog_id, catalog_id))
        self.store.save_catalog_service_with_providers(command, (provider,), ())
        self.conn.execute('UPDATE utility_plan_metadata SET catalog_service_id=? WHERE plan_id=?', (catalog_id, plan_id))
        self.conn.commit()

    @staticmethod
    def values(value):
        return (ChannelValue('main', Decimal(value)),)

    def install(self, household, stream, value='100'):
        prepared = self.meters.prepare(household, stream, 'install')
        return self.meters.commit(prepared, self.values(value))

    def reporting_clock(self, month):
        return patch.object(self.store, '_desktop_clock', lambda: reporting_day(month))

    def save_reading(self, stream, episode, reading, *, expected_revision):
        with self.reporting_clock(reading.month):
            return MeterStore(self.store.connection_factory).save_monthly_reading(
                stream, episode, reading, expected_revision=expected_revision,
            )

    def save_period(self, editor, inputs, readings=()):
        with self.reporting_clock(editor.month):
            return self.periods.save(editor, inputs, readings)

    def period_editor(self, household, month):
        with self.reporting_clock(month):
            return self.periods.editor(household, month)

    def save(self, household, month, value=None):
        editor = self.period_editor(household, month)
        readings = ()
        if value is not None:
            readings = tuple(HouseholdStreamInput(s.stream.stream_id, next(e.episode_id for e in s.episodes if e.closing is None), self.values(value)) for s in editor.streams)
        return self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)

    def change_saved_role_configuration(self, household, service, account, plan):
        from adapters.household_tariffs import HouseholdTariffs
        from application.desktop.household_contract import SharedRateEdit
        from core.households import HouseholdContext
        replacement = self.store.create_account(household, 'Future account')
        self.store.assign_service(household, service.service_id, '2026-03', replacement.account_id, plan.plan_id, expected_revision=service.revision)
        tariffs = HouseholdTariffs(self.store, lambda: date(2026, 2, 21))
        context = HouseholdContext('household', household, 1)
        preview = tariffs.preview(context, plan.plan_id, plan.revision, (SharedRateEdit('night', '2026-01-01', Decimal('9')), SharedRateEdit('day', '2026-01-01', Decimal('9'))))
        tariffs.confirm(context, preview.token, False)

    def saved_role_fixture(self):
        household = self.store.create_household('Report roles').household_id
        supplier = self.store.create_supplier('Report supplier').supplier_id
        external = self.store.create_supplier_account(household, supplier, 'RPT-1')
        account = self.store.create_account(household, 'Report account', external.supplier_account_id)
        plan = self.store.create_plan('electricity', 'Report rates', supplier, {key: (TariffRateDefinition('2026-01-01', Decimal(rate)),) for key, rate in (('night', '1'), ('day', '2'))})
        for stream, role, opening in (('report-a-day', 'day', '230'), ('report-z-night', 'night', '90')):
            channels = (MeasurementChannel('main', role, 'кВт·год'), MeasurementChannel('spare', role, 'кВт·год'))
            create_stream(self.meters, MeasurementStream(stream, household, channels))
        service = create_preset_service(self.store, household, 'electricity', 'Role electricity', '2026-01', account.account_id, plan.plan_id, submission_supplier_account_id=external.supplier_account_id, bindings=(('night', 'report-z-night', 'main'), ('day', 'report-a-day', 'main')))
        for stream, opening in (('report-a-day', '230'), ('report-z-night', '90')):
            self.meters.commit(self.meters.prepare(household, stream, 'install'), (ChannelValue('main', Decimal(opening)), ChannelValue('spare', Decimal('990'))))
        editor = self.periods.editor(household, '2026-01')
        inputs = tuple(HouseholdStreamInput(item.stream.stream_id, item.episodes[0].episode_id, (ChannelValue('main', Decimal('250' if item.stream.stream_id == 'report-a-day' else '100')), ChannelValue('spare', Decimal('999')))) for item in editor.streams)
        self.save_period(editor, (UtilityPeriodInput(service.service_id),), inputs)
        return household, service, account, plan


class HouseholdPeriodTests(HouseholdFixture):
    def test_shared_meter_zones_can_be_saved_and_amended_before_and_after_charging(self):
        from adapters.household_tariffs import HouseholdTariffs
        from application.desktop.household_contract import SharedRateEdit
        from core.households import HouseholdContext

        clock = [date(2026, 1, 31)]
        self.store._desktop_clock = lambda: clock[0]
        home = self.store.create_household('Early zones').household_id
        stream = 'early-zones'
        channels = tuple(MeasurementChannel(zone, zone, 'кВт·год') for zone in ('day', 'night'))
        create_stream(self.meters, MeasurementStream(stream, home, channels))
        rates = {key: (TariffRateDefinition('2026-01-01', Decimal(1)),) for key in ('day', 'night')}
        services = []
        plans = []
        for supplier_name, offset in (('Early', -1), ('Late', 2)):
            provider = self.store.create_supplier(supplier_name).supplier_id
            external = self.store.create_supplier_account(home, provider, supplier_name)
            account = self.store.create_account(home, supplier_name, external.supplier_account_id)
            plan = self.store.create_plan('electricity', supplier_name, provider, rates)
            plans.append(plan)
            services.append(create_preset_service(
                self.store, home, 'electricity', supplier_name, '2026-01', account.account_id, plan.plan_id,
                bindings=tuple((zone, stream, zone) for zone in ('day', 'night')),
            ))
            self.store.save_reporting_offset(offset, 0, provider_id=provider)
        state = self.meters.commit(self.meters.prepare(home, stream, 'install'), tuple(
            ChannelValue(zone, Decimal(0)) for zone in ('day', 'night')
        ))
        episode, = state.episodes

        def endpoint(zone, value):
            return HouseholdStreamInput(stream, episode.episode_id, (ChannelValue(zone, Decimal(value)),))

        editor = self.periods.reading_editor(home, None, amend=False)
        self.assertEqual('2026-01', editor.month)
        self.assertEqual((services[0].service_id,), editor.eligible_services)
        self.assertEqual((stream,), editor.eligible_streams)
        partial = self.periods.save(editor, (), (endpoint('day', 10),))
        self.assertTrue(partial.partial)
        self.assertEqual((), partial.charges)
        self.assertEqual((), self.periods.list_periods(home))
        with self.assertRaises(HouseholdConflictError):
            self.periods.save(editor, (), (endpoint('night', 0),))

        periods = HouseholdPeriods(SQLiteHouseholds(self.store.connection_factory, desktop_clock=lambda: clock[0]))
        amend = periods.reading_editor(home, None, amend=True)
        self.assertEqual(Decimal(10), amend.saved_readings[0].value)
        with self.assertRaises(ValueError):
            periods.amend(amend, (endpoint('day', -1),))
        self.assertEqual(partial, periods.read(home, '2026-01'))
        amended = periods.amend(amend, (endpoint('day', 11),))
        self.assertTrue(amended.partial)
        append = periods.reading_editor(home, None, amend=False)
        self.assertEqual(('night',), tuple(pending.channel_id for _, pending in append.pending_readings))
        complete = periods.save(append, (), (endpoint('night', 0),))
        self.assertFalse(complete.partial)
        self.assertEqual({service.service_id: Decimal(11) for service in services},
                         {charge.service_id: charge.calculated for charge in complete.charges})
        with self.assertRaises(HouseholdConflictError):
            periods.save(append, (), (endpoint('night', 0),))
        amend = periods.reading_editor(home, None, amend=True)
        corrected = periods.amend(amend, (endpoint('day', 12),))
        self.assertEqual([Decimal(12), Decimal(12)], [charge.calculated for charge in corrected.charges])

        clock[0] = date(2026, 2, 15)
        tariffs = HouseholdTariffs(periods.households, lambda: clock[0])
        context = HouseholdContext('household', home, 1)
        plan = plans[0]
        edits = (SharedRateEdit('day', '2026-01-01', Decimal(2)),)
        preview = tariffs.preview(context, plan.plan_id, plan.revision, edits)
        self.assertEqual(((home, '2026-01', services[0].service_id),), preview.eligible)

        clock[0] = date(2026, 2, 28)
        with self.assertRaises(HouseholdConflictError):
            tariffs.confirm(context, preview.token, True)
        self.assertEqual((), tariffs.preview(context, plan.plan_id, plan.revision, edits).eligible)
        with self.assertRaises(HouseholdError):
            periods.amend(amend, (endpoint('day', 13),))
        closed = periods.reading_editor(home, '2026-01', amend=True)
        self.assertEqual('2026-02', closed.open_month)
        self.assertTrue(all(reading.lock_reason for reading in closed.saved_readings))
        self.assertEqual(corrected, periods.read(home, '2026-01'))

    def test_skipped_service_uses_its_own_last_billed_shared_reading(self):
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.households import MeasurementBinding, MeterCapability
        from core.service_catalogue import (
            ProviderOffering,
            ServiceType,
            TariffMeasurementRole,
            TariffPlan,
        )

        clock = [date(2026, 2, 1)]
        self.store._desktop_clock = lambda: clock[0]
        home = self.store.create_household('Independent shared baselines').household_id
        provider = self.plan.supplier_id
        assert provider is not None
        external = self.store.create_supplier_account(home, provider, 'combined-baseline')
        account = self.store.create_account(home, 'Water account', external.supplier_account_id)
        shared, separate = 'shared-baseline', 'separate-baseline'
        for stream in (shared, separate):
            create_stream(self.meters, MeasurementStream(stream, home, (MeasurementChannel('main', 'main', 'м³'),)))
        simple = create_preset_service(
            self.store, home, 'water', 'One source', '2026-01', account.account_id, self.plan.plan_id,
            bindings=(('supply', shared, 'main'), ('drainage', shared, 'main')),
        )
        create_service_type(self.store, ServiceType('combined-baseline', 'Combined', 'volume'))
        create_provider_offering(self.store, ProviderOffering('combined-baseline-offer', provider, 'combined-baseline'))
        component = TariffComponentDefinition('sum', 'Sum', ChargeKind.METERED, 'м³', 'sum',
                                              (TariffRateDefinition('2026-01-01', Decimal(1)),))
        create_offered_plan(self.store, TariffPlan('combined-baseline-plan', 'combined-baseline-offer', 'Combined',
                                                 (component,), (TariffMeasurementRole('sum', 'Sum', 'м³'),)))
        binding = MeasurementBinding('prepared', 'sum', 'sum', '2026-01', tuple(
            MeterCapability(stream, 'main', 'м³') for stream in (shared, separate)
        ), 'SUM')
        dependent = create_offered_service(self.store, OfferedService(
            home, 'combined-baseline', 'combined-baseline-offer', 'combined-baseline-plan',
            account.account_id, '2026-01', 'Two sources', (binding,),
        ))
        streams = {stream: self.install(home, stream, '0').episodes[0].episode_id for stream in (shared, separate)}

        def submit(month_date, **values):
            clock[0] = month_date
            editor = self.periods.reading_editor(home, None, amend=False)
            return self.periods.save(editor, (), tuple(
                HouseholdStreamInput(stream, streams[stream], self.values(value)) for stream, value in values.items()
            ))

        january = submit(date(2026, 2, 1), **{shared: '10', separate: '5'})
        self.assertFalse(january.partial)
        february = submit(date(2026, 3, 1), **{shared: '20'})
        self.assertTrue(february.partial)
        self.assertEqual([(simple.service_id, Decimal(123))],
                         [(charge.service_id, charge.calculated) for charge in february.charges])
        newcomer = create_preset_service(
            self.store, home, 'water', 'New shared consumer', '2026-03', account.account_id, self.plan.plan_id,
            bindings=(('supply', shared, 'main'), ('drainage', shared, 'main')),
        )
        march = submit(date(2026, 4, 1), **{shared: '30', separate: '11'})
        self.assertFalse(march.partial)
        self.assertEqual({simple.service_id: Decimal(123), dependent.service_id: Decimal(26),
                          newcomer.service_id: Decimal(123)},
                         {charge.service_id: charge.calculated for charge in march.charges})
        self.assertEqual(february, self.periods.read(home, '2026-02'))

    def test_missing_later_supplier_amount_stays_pending_until_explicit_zero(self):
        from adapters.household_periods import HouseholdPeriodReader
        from application.catalogue_storage import CatalogServiceCommand
        from application.household_storage import ServiceSetup
        from core.service_catalogue import CatalogService

        clock = [date(2026, 2, 1)]
        self.store._desktop_clock = lambda: clock[0]
        home = self.store.create_household('Supplier amount').household_id
        provider = self.store.create_supplier('Late invoices').supplier_id
        supplier_account = self.store.create_supplier_account(home, provider, 'Invoice')
        payment_account = self.store.create_account(home, 'Late invoices', supplier_account.supplier_account_id)
        account = self.store.create_account(home, 'Household account')
        self.store.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('late-invoice', 'Late invoice')), (provider,), (),
        )
        billed_service = self.store.commit_service(self.store.prepare_service(ServiceSetup(
            home, provider, payment_account.account_id, 'monthly_amount', '2026-01', 'late-invoice',
        )))
        self.store.save_reporting_offset(3, 0, provider_id=provider)
        fixed_plan = self.store.create_plan(
            'garbage', 'Waste fee', rates={'monthly': (TariffRateDefinition('2026-01-01', Decimal(50)),)},
        )
        fixed = create_preset_service(self.store, home, 'garbage', 'Waste', '2026-01', account.account_id, fixed_plan.plan_id)
        editor = self.periods.reading_editor(home, None, amend=False)
        reader = HouseholdPeriodReader(self.periods, home)
        zero = UtilityPeriodInput(billed_service.service_id, billed=AmountUpdate(Decimal(0)))
        self.assertEqual((), reader.get_reminders(clock[0]))
        with self.assertRaises(HouseholdError):
            self.periods.save(editor, (zero,))
        partial = self.periods.save(editor, ())
        self.assertTrue(partial.partial)
        self.assertEqual((fixed.service_id,), tuple(charge.service_id for charge in partial.charges))
        clock[0] = date(2026, 2, 4)
        fresh = self.periods.reading_editor(home, None, amend=False)
        self.assertIn('Late invoice', reader.get_reminders(clock[0])[0].message)
        with self.assertRaises(HouseholdError):
            self.periods.save(fresh, ())
        complete = self.periods.save(fresh, (zero,))
        self.assertFalse(complete.partial)
        self.assertEqual(Decimal(0), next(charge.billed for charge in complete.charges if charge.service_id == billed_service.service_id))
        self.assertIn(partial.charges[0], complete.charges)

    def test_saved_endpoint_preparation_uses_exact_dependent_financial_facts(self):
        from adapters.household_ledger import HouseholdLedger

        self.install(self.a, 'a')
        original = self.services[self.a].service_id
        sibling = self.add_service(self.a, 'a', 'Shared water').service_id
        household = self.a
        account = self.accounts[household].account_id
        ledger = HouseholdLedger(self.store, household)
        self.save(household, '2026-01', '110')
        self.save(household, '2026-02', '120')

        def saved_reading():
            with self.reporting_clock('2026-02'):
                editor = self.periods.reading_editor(household, '2026-02', amend=True)
            reading, = editor.saved_readings
            self.assertEqual({original, sibling}, set(reading.service_ids))
            self.assertEqual(Decimal('120'), reading.value)
            return reading

        ledger.append_payment('2026-01', sibling, Decimal('200'), '2026-02-01')
        ledger.append_payment('2026-02', sibling, Decimal(0), '2026-03-01')
        self.assertIsNone(saved_reading().lock_reason)
        fact = ledger.append_payment('2026-02', sibling, Decimal('0.01'), '2026-03-01')
        self.assertEqual('Показник має чинну оплату', saved_reading().lock_reason)
        ledger.reverse_payment(account, fact, 'Correction')
        self.assertIsNone(saved_reading().lock_reason)
        unscoped = ledger.append_account_payment(account, '2026-02', Decimal('1'), '2026-03-01')
        self.assertEqual('Показник має чинну оплату', saved_reading().lock_reason)
        ledger.reverse_payment(account, unscoped, 'Correction')
        ledger.update_billed('2026-02', sibling, Decimal(0))
        self.assertEqual('Показник має нарахування постачальника', saved_reading().lock_reason)
        ledger.update_billed('2026-02', sibling, None)
        self.save(household, '2026-04', '145')
        self.assertEqual('Місяць закритий для виправлення показників', saved_reading().lock_reason)

    def test_saved_reading_amendment_rolls_back_and_tracks_accounting_closure(self):
        from adapters.household_ledger import HouseholdLedger
        from adapters.household_periods import HouseholdPeriodReader

        household = self.a
        service = self.services[household].service_id
        sibling = self.add_service(household, 'a', 'Shared water').service_id
        episode = self.install(household, 'a').episodes[0].episode_id
        month = '2026-02'
        self.save(household, month, '120')
        ledger = HouseholdLedger(self.store, household)

        def prepare():
            with self.reporting_clock(month):
                return self.periods.reading_editor(household, month, amend=True)

        def amend(expected, raw):
            with self.reporting_clock(month):
                return self.periods.amend(expected, (HouseholdStreamInput('a', episode, self.values(raw)),))

        before_payment = prepare()
        payment = ledger.append_payment(month, sibling, Decimal('0.01'), '2026-03-01')
        with self.assertRaises(HouseholdConflictError):
            amend(before_payment, '125')
        ledger.reverse_payment(self.accounts[household].account_id, payment, 'Entered in error')
        expected = prepare()
        before = tuple(self.conn.iterdump())
        self.conn.execute("CREATE TEMP TRIGGER fail_amend BEFORE UPDATE OF calculated ON household_charges "
                          "WHEN (SELECT count(*) FROM household_charges WHERE revision>0)=1 "
                          "BEGIN SELECT RAISE(ABORT,'amendment write failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'amendment write failure'):
            amend(expected, '125')
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.conn.execute('DROP TRIGGER fail_amend')
        self.assertEqual((Decimal(303), Decimal(303)), tuple(c.calculated for c in amend(expected, '125').charges))

        for service_id in (service, sibling):
            revision = self.store.resolve_service(household, service_id, month).service.revision
            disconnect_service(self.store, household, service_id, month, expected_revision=revision)
        with self.store.transaction(write=True) as conn:
            self.meters.close_dormant(conn, household, 'a', month)
        self.assertEqual((Decimal(327), Decimal(327)), tuple(c.calculated for c in amend(prepare(), '127').charges))
        with self.store.transaction() as conn:
            self.assertEqual(self.values('127'), self.meters.owned(conn, household, 'a').episodes[0].closing_values)
        reader = HouseholdPeriodReader(HouseholdPeriods(self.store), household)
        detail = reader.get_utility_details(month, sibling)
        assert detail is not None
        self.assertEqual(Decimal(127), detail.readings[0].value)
        inactive = self.store.resolve_service(household, service, '2026-03').service
        self.meters.resume(household, service, '2026-03', (), expected_revision=inactive.revision)
        with self.store.transaction() as conn:
            reopened = self.meters.owned(conn, household, 'a').episodes[0]
        self.assertEqual(episode, reopened.episode_id)
        self.assertEqual((MonthlyReading(month, self.values('127')),), reopened.readings)
        following = self.save(household, '2026-03', '130')
        self.assertEqual((Decimal(39),), tuple(c.calculated for c in following.charges))

    def test_split_tariff_rounds_component_once_when_saved_and_amended(self):
        household, month = self.b, '2026-02'
        plan = self.store.create_plan('water', 'Split', None, {
            'supply': (TariffRateDefinition('2026-01-01', Decimal('14.17')),
                       TariffRateDefinition('2026-02-15', Decimal('28.87'))),
            'drainage': (TariffRateDefinition('2026-01-01', Decimal('2')),),
            'subscription': (TariffRateDefinition('2026-01-01', Decimal('3')),),
        })
        service = create_preset_service(self.store,
            household, 'water', 'Split water', '2026-01', self.accounts[household].account_id, plan.plan_id,
            bindings=(('supply', 'b', 'main'), ('drainage', 'b', 'main')),
        ).service_id
        episode = self.install(household, 'b').episodes[0].episode_id

        def supply(snapshot):
            charge = next(c for c in snapshot.charges if c.service_id == service)
            return charge.calculated, tuple(line.amount for line in charge.lines if line.component_key == 'supply')

        self.assertEqual((Decimal('214.68'), (Decimal('63.77'), Decimal('129.91'))),
                         supply(self.save(household, month, '109')))
        with self.reporting_clock(month):
            expected = self.periods.reading_editor(household, month, amend=True)
            amended = self.periods.amend(expected, (HouseholdStreamInput('b', episode, self.values('119')),))
        # 9.5 x 14.17 + 9.5 x 28.87 = 408.88; rounding each interval would give 408.87 or 408.89.
        self.assertEqual((Decimal('449.88'), (Decimal('134.62'), Decimal('274.26'))), supply(amended))

    def test_fixed_garbage_saved_without_readings(self):
        from adapters.household_periods import HouseholdPeriodReader
        from core.period_workflow import CalculationDetailsStatus
        from core.services import BillingMode

        household = self.store.create_household('Waste').household_id
        account = self.store.create_account(household, 'Waste account')
        plan = self.store.create_plan('garbage', 'Waste rate', rates={'monthly': (TariffRateDefinition('2026-01-01', Decimal('47.06')),)})
        service = create_preset_service(self.store, household, 'garbage', 'Waste', '2026-02', account.account_id, plan.plan_id)
        editor = self.period_editor(household, '2026-02')
        self.assertEqual((), editor.streams)
        charge = self.save_period(editor, (UtilityPeriodInput(service.service_id),)).charges[0]
        self.assertEqual(Decimal('47.06'), charge.calculated)
        self.assertEqual(Decimal('47.06'), sum(line.amount for line in charge.lines))
        period_details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-02')
        assert period_details is not None
        details = period_details.utilities[0]
        self.assertEqual(BillingMode.FIXED, details.billing_mode)
        self.assertEqual(CalculationDetailsStatus.SNAPSHOT, details.calculation_details)
        self.assertEqual(Decimal('47.06'), details.calculated)
        self.assertEqual('Фіксований тариф', cast(tuple[PeriodUtility, ...], HouseholdPeriodReader(self.periods, household).get_utilities('2026-02'))[0].description)
        replacement = self.store.create_account(household, 'Future')
        self.store.assign_service(household, service.service_id, '2026-03', replacement.account_id, plan.plan_id, expected_revision=service.revision)
        self.assertEqual('Фіксований тариф', cast(tuple[PeriodUtility, ...], HouseholdPeriodReader(self.periods, household).get_utilities('2026-02'))[0].description)

    def test_explicit_fixed_description_uses_frozen_plan(self):
        from adapters.household_periods import HouseholdPeriodReader
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan

        household = self.store.create_household('Fixed').household_id
        supplier = self.store.create_supplier('Fixed supplier')
        external = self.store.create_supplier_account(household, supplier.supplier_id, 'fixed')
        account = self.store.create_account(household, 'Account', external.supplier_account_id)
        create_service_type(self.store, ServiceType('fixed-type', 'Fixed', 'none'))
        create_provider_offering(self.store, ProviderOffering('fixed-offer', supplier.supplier_id, 'fixed-type'))
        create_offered_plan(self.store, TariffPlan('fixed-plan', 'fixed-offer', 'Fixed',
            (TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal('5')),)),), ()))
        self.map_utility_plan('fixed-plan', supplier.supplier_id)
        service = create_offered_service(self.store, OfferedService(household, 'fixed-type', 'fixed-offer',
            'fixed-plan', account.account_id, '2026-01', 'Fixed', ()))
        charge = self.save_period(self.periods.editor(household, '2026-01'), (UtilityPeriodInput(service.service_id),)).charges[0]
        self.assertEqual(Decimal('5'), charge.calculated)
        reader = HouseholdPeriodReader(self.periods, household)
        self.assertEqual('Фіксований тариф', cast(tuple[PeriodUtility, ...], reader.get_utilities('2026-01'))[0].description)

    def test_mixed_fixed_quantity_plan_is_not_fixed_description(self):
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan

        provider = self.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?', (self.accounts[self.a].supplier_account_id,)).fetchone()[0]
        create_service_type(self.store, ServiceType('quantity-type', 'Quantity', 'none'))
        create_provider_offering(self.store, ProviderOffering('quantity-offer', provider, 'quantity-type'))
        component = TariffComponentDefinition('quantity', 'Quantity', ChargeKind.QUANTITY, 'м³', rates=(TariffRateDefinition('2026-01-01', Decimal('5')),))
        fixed = TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal('1')),))
        create_offered_plan(self.store, TariffPlan('quantity-plan', 'quantity-offer', 'Quantity', (component, fixed), ()))
        self.map_utility_plan('quantity-plan', provider)
        with self.assertRaises(HouseholdError):
            create_offered_service(self.store, OfferedService(self.a, 'quantity-type', 'quantity-offer', 'quantity-plan', self.accounts[self.a].account_id, '2026-01', 'Quantity', ()))

    def test_mixed_metered_plan_is_not_fixed_description(self):
        from adapters.household_periods import HouseholdPeriodReader
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        self.assertEqual('Показник: 110', cast(tuple[PeriodUtility, ...], HouseholdPeriodReader(self.periods, self.a).get_utilities('2026-01'))[0].description)

    def test_saved_roles_select_exact_bound_sources_in_preset_order(self):
        from dataclasses import replace

        from adapters.household_periods import HouseholdPeriodReader
        household, _, _, _ = self.saved_role_fixture()
        charge = self.periods.read(household, '2026-01').charges[0]
        self.assertEqual('Показники: Ніч 100 | День 250', cast(tuple[PeriodUtility, ...], HouseholdPeriodReader(self.periods, household).get_utilities('2026-01'))[0].description)
        details = HouseholdPeriodReader._details(charge)
        self.assertEqual(('night', 'day'), details.active_channel_keys)
        self.assertEqual((Decimal('100'), Decimal('250')), tuple(r.value for r in details.readings))
        self.assertEqual((Decimal('90'), Decimal('230')), tuple(r.previous for r in details.readings))
        self.assertEqual(Decimal('50'), details.calculated)
        payload = json.loads(charge.provenance)
        payload['streams'].reverse()
        for stream in payload['streams']:
            stream['stream']['channels'].reverse()
        self.assertEqual(details, HouseholdPeriodReader._details(replace(charge, provenance=json.dumps(payload))))
        self.assertEqual(charge, self.periods.read(household, '2026-01').charges[0])

    def test_saved_role_projection_missing_endpoints_never_substitutes_spare(self):
        from dataclasses import replace

        from adapters.household_periods import HouseholdPeriodReader
        household, _, _, _ = self.saved_role_fixture()
        charge = self.periods.read(household, '2026-01').charges[0]
        payload = json.loads(charge.provenance)
        night = next(s for s in payload['streams'] if s['stream']['stream_id'] == 'report-z-night')
        for endpoint in night['episodes'][0]['readings']:
            endpoint['values'] = [v for v in endpoint['values'] if v['channel_id'] == 'spare']
        projected = HouseholdPeriodReader._details(replace(charge, provenance=json.dumps(payload)))
        self.assertEqual(('night', 'day'), projected.active_channel_keys)
        self.assertEqual((('day', Decimal('250')),), tuple((r.channel_key, r.value) for r in projected.readings))
        night['episodes'] = []
        self.assertEqual(projected, HouseholdPeriodReader._details(replace(charge, provenance=json.dumps(payload))))

    def test_description_uses_saved_endpoints_and_keeps_missing_role_title(self):
        from dataclasses import replace
        from unittest.mock import patch

        from adapters.household_periods import HouseholdPeriodReader

        household, _, _, _ = self.saved_role_fixture()
        snapshot = self.periods.read(household, '2026-01')
        charge = snapshot.charges[0]
        payload = json.loads(charge.provenance)
        night = next(s for s in payload['streams'] if s['stream']['stream_id'] == 'report-z-night')
        day = next(s for s in payload['streams'] if s['stream']['stream_id'] == 'report-a-day')
        for endpoint in night['episodes'][0]['readings']:
            endpoint['values'] = [v for v in endpoint['values'] if v['channel_id'] == 'spare']
        for endpoint in day['episodes'][0]['readings']:
            for value in endpoint['values']:
                if value['channel_id'] == 'main':
                    value['value'] = '250.125'
        altered = replace(snapshot, charges=(replace(charge, provenance=json.dumps(payload)),))
        reader = HouseholdPeriodReader(self.periods, household)
        with patch.object(self.periods, 'read', return_value=altered):
            self.assertEqual('Показники: День 250.125', cast(tuple[PeriodUtility, ...], reader.get_utilities('2026-01'))[0].description)
        self.assertEqual(snapshot, self.periods.read(household, '2026-01'))

    def test_multiple_explicit_saved_role_titles_and_units(self):
        from dataclasses import replace
        from unittest.mock import patch

        from adapters.household_periods import HouseholdPeriodReader

        household, _, _, _ = self.saved_role_fixture()
        snapshot = self.periods.read(household, '2026-01')
        charge = snapshot.charges[0]
        payload = json.loads(charge.provenance)
        payload['measurement_bindings'] = []
        payload['measurement_roles'] = [
            {'role_key': 'night', 'title': 'Night role', 'unit': 'kWh'},
            {'role_key': 'day', 'title': 'Day role', 'unit': 'kWh'},
        ]
        payload['billing_mode'] = 'metered'
        altered = replace(snapshot, charges=(replace(charge, provenance=json.dumps(payload)),))
        with patch.object(self.periods, 'read', return_value=altered):
            reader = HouseholdPeriodReader(self.periods, household)
            self.assertEqual('Показники: Night role 100 kWh | Day role 250 kWh', cast(tuple[PeriodUtility, ...], reader.get_utilities('2026-01'))[0].description)

    def test_explicit_multiple_quantities_preserve_order_and_zero(self):
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan

        provider = self.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?', (self.accounts[self.a].supplier_account_id,)).fetchone()[0]
        create_service_type(self.store, ServiceType('quantity-type', 'Quantity', 'none'))
        create_provider_offering(self.store, ProviderOffering('quantity-offer', provider, 'quantity-type'))
        component = TariffComponentDefinition('quantity', 'Quantity', ChargeKind.QUANTITY, 'м³', rates=(TariffRateDefinition('2026-01-01', Decimal('5')),))
        other = TariffComponentDefinition('other', 'Other', ChargeKind.QUANTITY, 'шт', rates=(TariffRateDefinition('2026-01-01', Decimal('1')),))
        create_offered_plan(self.store, TariffPlan('quantity-plan', 'quantity-offer', 'Quantity', (component, other), ()))
        self.map_utility_plan('quantity-plan', provider)
        with self.assertRaises(HouseholdError):
            create_offered_service(self.store, OfferedService(self.a, 'quantity-type', 'quantity-offer', 'quantity-plan', self.accounts[self.a].account_id, '2026-01', 'Quantity', ()))

    def test_water_gas_shared_main_filters_extra_channels_and_deduplicates(self):
        from adapters.household_periods import HouseholdPeriodReader
        household = self.store.create_household('Shared main').household_id
        account = self.store.create_account(household, 'Shared account')
        create_stream(self.meters, MeasurementStream('shared-main', household, (MeasurementChannel('main', 'main', 'м³'), MeasurementChannel('gas', 'main', 'м³'), MeasurementChannel('spare', 'main', 'м³'))))
        gas = self.store.create_plan('gas', 'Gas', rates={'usage': (TariffRateDefinition('2026-01-01', Decimal('1')),)})
        water = self.store.create_plan('water', 'Water', rates={key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        services = {}
        for key, plan, bindings in (('gas', gas, (('usage', 'shared-main', 'gas'),)), ('water', water, (('supply', 'shared-main', 'main'), ('drainage', 'shared-main', 'main')))):
            services[key] = create_preset_service(self.store, household, key, key, '2026-01', account.account_id, plan.plan_id, bindings=bindings)
        self.meters.commit(self.meters.prepare(household, 'shared-main', 'install'), (ChannelValue('main', Decimal('90')), ChannelValue('gas', Decimal('60')), ChannelValue('spare', Decimal('990'))))
        editor = self.periods.editor(household, '2026-01')
        self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), (HouseholdStreamInput('shared-main', editor.streams[0].episodes[0].episode_id, (ChannelValue('main', Decimal('100')), ChannelValue('gas', Decimal('70')), ChannelValue('spare', Decimal('999')))),))
        reader = HouseholdPeriodReader(self.periods, household)
        self.assertEqual({'Показник: 70', 'Показник: 100'}, {u.description for u in reader.get_utilities('2026-01')})
        details = reader.get_period_details('2026-01')
        assert details is not None
        self.assertEqual(2, len(details.utilities))
        for utility in details.utilities:
            self.assertEqual(('main',), utility.active_channel_keys)
            self.assertEqual((Decimal('70' if utility.preset_key == 'gas' else '100'),), tuple(r.value for r in utility.readings))

        self.store._desktop_clock = lambda: date(2026, 2, 15)
        water_id = services['water'].service_id
        gas_id = services['gas'].service_id
        form = self.periods.prepare_terminal(household, water_id, date(2026, 2, 15), resource_stop=True)
        self.assertEqual((water_id,), tuple(service.service_id for service, _, _ in form.services))
        episode = editor.streams[0].episodes[0].episode_id
        self.periods.commit_terminal(form, (
            HouseholdStreamInput('shared-main', episode, (ChannelValue('main', Decimal('105')),)),
        ))
        self.assertEqual((water_id,), tuple(charge.service_id for charge in self.periods.read(household, '2026-02').charges))
        self.assertTrue(self.store.resolve_service(household, gas_id, '2026-03').activity.active)
        self.assertIsNone(list_streams(self.meters, household)[0].episodes[0].closing)

    def test_electricity_one_stream_duplicate_instances_keep_semantic_roles(self):
        from adapters.household_periods import HouseholdPeriodReader
        household = self.store.create_household('One stream').household_id
        account = self.store.create_account(household, 'One stream account')
        plan = self.store.create_plan('electricity', 'One stream rates', rates={key: (TariffRateDefinition('2026-01-01', Decimal(rate)),) for key, rate in (('night', '1'), ('day', '2'))})
        create_stream(self.meters, MeasurementStream('one-stream', household, (MeasurementChannel('a', 'day', 'кВт·год'), MeasurementChannel('z', 'night', 'кВт·год'), MeasurementChannel('spare', 'day', 'кВт·год'))))
        for title in ('Electricity one', 'Electricity two'):
            create_preset_service(self.store, household, 'electricity', title, '2026-01', account.account_id, plan.plan_id, bindings=(('night', 'one-stream', 'z'), ('day', 'one-stream', 'a')))
        self.meters.commit(self.meters.prepare(household, 'one-stream', 'install'), (ChannelValue('z', Decimal('90')), ChannelValue('a', Decimal('230')), ChannelValue('spare', Decimal('990'))))
        snapshot, = list_streams(self.meters, household)
        meter = physical_meter('one-stream', 'electricity', True, '2026-01', snapshot, household, '2026-01')
        assert meter is not None
        group = MeterGroup('electricity', '', (('day', 'day', 'day', 'кВт·год'),))
        self.assertIsNone(match_meter_group(group, meter))
        editor = self.periods.editor(household, '2026-01')
        self.save_period(editor, tuple(UtilityPeriodInput(item.service.service_id) for item in editor.services), (HouseholdStreamInput('one-stream', editor.streams[0].episodes[0].episode_id, (ChannelValue('z', Decimal('100')), ChannelValue('a', Decimal('250')), ChannelValue('spare', Decimal('999')))),))
        details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-01')
        assert details is not None
        self.assertEqual({'Показники: Ніч 100 | День 250'}, {u.description for u in HouseholdPeriodReader(self.periods, household).get_utilities('2026-01')})
        self.assertEqual({'Electricity one', 'Electricity two'}, {item.title for item in details.utilities})
        for item in details.utilities:
            self.assertEqual(('night', 'day'), item.active_channel_keys)
            self.assertEqual((Decimal('100'), Decimal('250')), tuple(r.value for r in item.readings))
            self.assertEqual(Decimal('50'), item.calculated)

    def test_two_households_duplicate_instances_and_shared_water_quantity(self):
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        hot = self.add_service(self.a, 'a', 'Hot water')
        first = self.save(self.a, '2026-01', '110')
        second = self.save(self.b, '2026-01', '107')
        self.assertEqual({c.service_id for c in first.charges}, {self.services[self.a].service_id, hot.service_id})
        self.assertEqual([c.calculated for c in first.charges], [Decimal('123'), Decimal('123')])
        self.assertEqual(second.charges[0].calculated, Decimal('87'))
        self.assertNotEqual(first.charges[0].account_id, second.charges[0].account_id)
        for charge in first.charges:
            quantities = {line.component_key: line.quantity for line in charge.lines}
            self.assertEqual(quantities, {'supply': Decimal('10'), 'drainage': Decimal('10'), 'subscription': None})
            self.assertEqual(charge.payment_account_text, 'same text')
            self.assertIsNone(charge.submission_account_text)
            self.assertEqual(json.loads(charge.provenance)['metered_quantities'], [{'key': 'drainage', 'value': '10'}, {'key': 'supply', 'value': '10'}])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM metering_reading_months').fetchone()[0], 2)
        self.assertEqual(self.periods.read(self.a, '2026-01'), first)
        self.assertEqual(self.periods.list_periods(self.b), ('2026-01',))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM periods').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM metering_activations').fetchone()[0], 0)

    def test_late_failure_rolls_back_endpoints_snapshots_scope_and_reuses_connection(self):
        self.install(self.a, 'a')
        self.add_service(self.a, 'a', 'Second')
        self.conn.execute("CREATE TEMP TRIGGER fail_second BEFORE INSERT ON household_charges WHEN (SELECT count(*) FROM household_charges)=1 BEGIN SELECT RAISE(ABORT,'injected late failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'injected late failure'):
            self.save(self.a, '2026-01', '110')
        for table in ('household_charges', 'household_periods', 'household_charge_lines', 'household_charge_provenance', 'household_write_scope', 'metering_reading_months'):
            self.assertEqual(self.conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0, table)
        self.assertFalse(self.conn.in_transaction)
        self.conn.execute('DROP TRIGGER fail_second')
        self.assertEqual(len(self.save(self.a, '2026-01', '110').charges), 2)

    def test_terminal_first_preserves_distinct_shared_month_end_and_partial_state(self):
        episode = self.install(self.a, 'a').episodes[0].episode_id
        retiring = self.services[self.a].service_id
        continuing = self.add_service(self.a, 'a', 'Continuing water').service_id
        disconnect_service(self.store, self.a, retiring, '2026-02', expected_revision=0)
        day = date(2026, 2, 10)
        with self.store.transaction(write=True) as conn:
            retained = prepare_terminal_settlement(conn, self.a, retiring, '2026-02', day, closure_date=day)
            assert retained is not None
            self.periods.save_terminal(conn, retained, (HouseholdStreamInput('a', episode, self.values('105')),))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM metering_reading_months').fetchone()[0], 0)
        payload = json.loads(self.conn.execute('SELECT payload FROM household_terminal_settlements').fetchone()[0])
        self.assertEqual(payload['observations'][0]['observation_kind'], 'dated')
        periods = HouseholdPeriods(SQLiteHouseholds(self.store.connection_factory, desktop_clock=lambda: date(2026, 3, 1)))
        editor = periods.editor(self.a, '2026-02')
        self.assertIsNone(editor.period_revision)
        self.assertEqual(tuple(s.service.service_id for s in editor.services), (continuing,))
        with self.assertRaisesRegex(HouseholdConflictError, 'changed|already settled'):
            with self.store.transaction(write=True) as conn:
                self.periods.save_terminal(conn, retained)
        result = periods.save(editor, (UtilityPeriodInput(continuing),), (
            HouseholdStreamInput('a', episode, self.values('115')),
        ))
        self.assertEqual({c.service_id: c.calculated for c in result.charges}, {
            retiring: Decimal('63'), continuing: Decimal('183'),
        })
        self.assertIsNotNone(periods.editor(self.a, '2026-02').period_revision)
        from adapters.household_ledger import HouseholdLedger

        ledger = HouseholdLedger(self.store, self.a)
        ledger.update_billed('2026-02', retiring, Decimal('63'))
        saved = periods.reading_editor(self.a, '2026-02', amend=True).saved_readings
        dated = next(reading for reading in saved if reading.observation_kind == 'dated')
        ordinary = next(reading for reading in saved if reading.observation_kind == 'ordinary')
        self.assertEqual((Decimal('105'), (retiring,)), (dated.value, dated.service_ids))
        self.assertEqual('Це кінцевий показник за окремою датою', dated.lock_reason)
        self.assertEqual((Decimal('115'), (continuing,)), (ordinary.value, ordinary.service_ids))
        self.assertIsNone(ordinary.lock_reason)

    def test_terminal_month_end_reuses_ordinary_observation_without_accepting_redundant_input(self):
        installed = self.install(self.a, 'a')
        episode = installed.episodes[0].episode_id
        retiring = self.services[self.a].service_id
        self.add_service(self.a, 'a', 'Continuing water')
        also_retiring = self.add_service(self.a, 'a', 'Also retiring')
        disconnect_service(self.store, self.a, retiring, '2026-02', expected_revision=0)
        disconnect_service(self.store, self.a, also_retiring.service_id, '2026-02', expected_revision=0)
        self.save_reading('a', episode, MonthlyReading('2026-02', self.values('105')), expected_revision=installed.revision)
        day = date(2026, 2, 28)
        with self.reporting_clock('2026-02'), self.store.transaction() as conn:
            retained = prepare_terminal_settlement(conn, self.a, retiring, '2026-02', day, closure_date=day)
        assert retained is not None
        with self.assertRaisesRegex(HouseholdError, 'Unexpected terminal endpoint'):
            with self.reporting_clock('2026-02'), self.store.transaction(write=True) as conn:
                self.periods.save_terminal(conn, retained, (HouseholdStreamInput('a', episode, self.values('105')),))
        with self.reporting_clock('2026-02'), self.store.transaction(write=True) as conn:
            self.periods.save_terminal(conn, retained)
        with self.reporting_clock('2026-02'), self.store.transaction(write=True) as conn:
            second = prepare_terminal_settlement(
                conn, self.a, also_retiring.service_id, '2026-02', day, closure_date=day,
            )
            assert second is not None
            self.periods.save_terminal(conn, second)
        observations = [
            json.loads(payload)['observations'][0]
            for (payload,) in self.conn.execute('SELECT payload FROM household_terminal_settlements')
        ]
        self.assertEqual([item['observation_kind'] for item in observations], ['ordinary', 'ordinary'])

    def test_partial_month_prepares_locked_ordinary_reading_without_consuming_create(self):
        from adapters.household_ledger import HouseholdLedger

        installed = self.install(self.a, 'a')
        retiring = self.services[self.a].service_id
        continuing = self.add_service(self.a, 'a', 'Continuing water').service_id
        disconnect_service(self.store, self.a, retiring, '2026-02', expected_revision=0)
        self.save_reading(
            'a', installed.episodes[0].episode_id, MonthlyReading('2026-02', self.values('110')),
            expected_revision=installed.revision,
        )
        day = date(2026, 2, 28)
        with self.reporting_clock('2026-02'):
            retained = self.periods.prepare_terminal(self.a, retiring, day, resource_stop=False)
            self.periods.commit_terminal(retained, ())
            HouseholdLedger(self.store, self.a).update_billed('2026-02', retiring, Decimal(0))
            saved = self.periods.reading_editor(self.a, '2026-02', amend=True)
            ordinary, = saved.saved_readings
            self.assertEqual((Decimal('110'), 'ordinary'), (ordinary.value, ordinary.observation_kind))
            self.assertEqual('Показник має нарахування постачальника', ordinary.lock_reason)
            self.assertEqual({retiring, continuing}, {service for service, _ in ordinary.dependent_accounts})
            create = self.periods.reading_editor(self.a, '2026-02', amend=False)
            self.assertIsNone(create.period_revision)
            self.assertEqual((continuing,), tuple(service.service.service_id for service in create.services))

    def test_later_shared_charge_does_not_claim_retiring_services_unbilled_interval(self):
        episode = self.install(self.a, 'a').episodes[0].episode_id
        retiring = self.services[self.a].service_id
        continuing = self.add_service(self.a, 'a', 'Continuing water').service_id
        disconnect_service(self.store, self.a, retiring, '2026-02', expected_revision=0)
        at_month_end = self.save(self.a, '2026-03', '115')
        self.assertEqual(tuple(c.service_id for c in at_month_end.charges), (continuing,))
        day = date(2026, 2, 10)
        for value in ('118', '105'):
            with self.subTest(value=value):
                endpoint = HouseholdStreamInput('a', episode, self.values(value))
                with self.store.transaction() as conn:
                    retained = prepare_terminal_settlement(conn, self.a, retiring, '2026-02', day, closure_date=day)
                assert retained is not None
                if value == '118':
                    with self.assertRaisesRegex(ValueError, 'must not decrease'):
                        with self.store.transaction(write=True) as conn:
                            self.periods.save_terminal(conn, retained, (endpoint,))
                    self.assertEqual(self.periods.read(self.a, '2026-03'), at_month_end)
                else:
                    with self.store.transaction(write=True) as conn:
                        closed = self.periods.save_terminal(conn, retained, (endpoint,))
                    charges = {c.service_id: c for c in closed.charges}
                    self.assertEqual(self.periods.read(self.a, '2026-03'), at_month_end)
                    self.assertEqual(charges[retiring].calculated, Decimal('63'))

    def test_resource_stop_schedules_and_atomically_bills_shared_consumers(self):
        clock = [datetime(2026, 2, 14, 21, 59, tzinfo=UTC)]
        self.store._desktop_clock = lambda: clock[0]
        episode = self.install(self.a, 'a').episodes[0].episode_id
        root = self.services[self.a].service_id
        shared = self.add_service(self.a, 'a', 'Shared drainage')
        day = date(2026, 2, 15)
        form = self.periods.prepare_terminal(self.a, root, day, resource_stop=True)
        self.assertFalse(form.actionable)
        self.assertEqual({service.service_id for service, _, _ in form.services}, {root, shared.service_id})
        self.periods.commit_terminal(form, ())
        with self.assertRaisesRegex(HouseholdError, 'заплановане'):
            self.add_service(self.a, 'a', 'Late consumer')
        self.assertEqual(self.periods.list_periods(self.a), ())
        clock[0] = datetime(2026, 2, 14, 22, tzinfo=UTC)
        self.periods = HouseholdPeriods(self.store)
        form = self.periods.prepare_terminal(self.a, root, day, resource_stop=True)
        self.assertTrue(form.actionable)
        self.assertEqual(len(form.endpoints), 1)
        endpoint = HouseholdStreamInput('a', episode, self.values('105'))
        self.conn.execute("CREATE TEMP TRIGGER fail_group BEFORE INSERT ON household_terminal_settlements "
                          "WHEN (SELECT count(*) FROM household_terminal_settlements) = 1 "
                          "BEGIN SELECT RAISE(ABORT,'group failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'group failure'):
            self.periods.commit_terminal(form, (endpoint,))
        self.assertEqual(self.periods.list_periods(self.a), ())
        self.assertTrue(self.store.resolve_service(self.a, root, '2026-03').activity.active)
        self.conn.execute('DROP TRIGGER fail_group')
        self.periods.commit_terminal(form, (endpoint,))
        self.assertEqual([(row.service_id, row.calculated) for row in self.periods.read(self.a, '2026-02').charges],
                         sorted(((root, Decimal('63')), (shared.service_id, Decimal('63')))))
        self.assertFalse(self.store.resolve_service(self.a, root, '2026-03').activity.active)
        self.assertFalse(self.store.resolve_service(self.a, shared.service_id, '2026-03').activity.active)

    def test_late_terminal_closure_failure_rolls_back_then_closes_accounting_episode(self):
        episode = self.install(self.a, 'a').episodes[0].episode_id
        service = self.services[self.a].service_id
        disabled = disconnect_service(self.store, self.a, service, '2026-02', expected_revision=0)
        day = date(2026, 2, 10)
        with self.store.transaction() as conn:
            retained = prepare_terminal_settlement(conn, self.a, service, '2026-02', day, closure_date=day)
        assert retained is not None
        endpoint = HouseholdStreamInput('a', episode, self.values('105'))
        self.conn.execute("CREATE TEMP TRIGGER fail_terminal_close BEFORE UPDATE OF closing_month ON metering_episodes BEGIN SELECT RAISE(ABORT,'terminal closure failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'terminal closure failure'):
            with self.store.transaction(write=True) as conn:
                self.periods.save_terminal(conn, retained, (endpoint,))
        self.assertEqual(self.periods.list_periods(self.a), ())
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_terminal_settlements').fetchone()[0], 0)
        self.conn.execute('DROP TRIGGER fail_terminal_close')
        with self.store.transaction(write=True) as conn:
            result = self.periods.save_terminal(conn, retained, (endpoint,))
        self.assertEqual(result.charges[0].calculated, Decimal('63'))
        with self.store.transaction() as conn:
            saved = self.meters.owned(conn, self.a, 'a').episodes[0]
        self.assertEqual(saved.closing_values, self.values('105'))
        self.assertEqual(saved.readings, ())
        self.meters.resume(self.a, service, '2026-03', (), expected_revision=disabled.revision)
        following = self.save(self.a, '2026-03', '120')
        self.assertEqual(following.charges[0].calculated, Decimal('183'))
        with self.store.transaction() as conn:
            reopened = self.meters.owned(conn, self.a, 'a').episodes[0]
        self.assertEqual(reopened.episode_id, episode)
        self.assertEqual(tuple(reading.month for reading in reopened.readings), ('2026-03',))

    def test_continuing_provider_successor_requires_and_uses_its_own_final_baseline(self):
        episode = self.install(self.a, 'a').episodes[0].episode_id
        service = self.services[self.a].service_id
        provider = self.store.create_supplier('Successor').supplier_id
        external = self.store.create_supplier_account(self.a, provider, 'SUCCESSOR')
        account = self.store.create_account(self.a, 'Successor settlement', external.supplier_account_id)
        plan = self.store.create_plan('water', 'Successor', provider, {
            component.key: component.rates for component in self.plan.components
        })
        self.store.assign_service(self.a, service, '2026-03', account.account_id, plan.plan_id, expected_revision=0)
        with self.assertRaisesRegex(HouseholdError, 'Complete prior final readings'):
            self.save(self.a, '2026-03', '120')
        day = date(2026, 2, 10)
        retained = self.periods.prepare_terminal(self.a, service, day, resource_stop=False)
        self.periods.commit_terminal(retained, (HouseholdStreamInput('a', episode, self.values('105')),))
        first = self.periods.read(self.a, '2026-02')
        following = self.save(self.a, '2026-03', '120')
        self.assertEqual(first.charges[0].account_id, self.accounts[self.a].account_id)
        self.assertEqual(following.charges[0].account_id, account.account_id)
        self.assertEqual(following.charges[0].calculated, Decimal('183'))
        with self.store.transaction() as conn:
            readings = self.meters.owned(conn, self.a, 'a').episodes[0].readings
        self.assertEqual(tuple(value.month for value in readings), ('2026-03',))

    def test_late_endpoint_closure_failure_rolls_back_saved_charge(self):
        opened = self.install(self.a, 'a').episodes[0]
        disabled = disconnect_service(self.store, self.a, self.services[self.a].service_id, '2026-01', expected_revision=0)
        self.conn.execute("CREATE TEMP TRIGGER fail_close BEFORE UPDATE OF closing_month ON metering_episodes BEGIN SELECT RAISE(ABORT,'endpoint failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'endpoint failure'):
            self.save(self.a, '2026-01', '110')
        self.assertEqual(self.periods.list_periods(self.a), ())
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
        self.conn.execute('DROP TRIGGER fail_close')
        self.assertEqual(self.save(self.a, '2026-01', '110').charges[0].calculated, Decimal('123'))

        saved = self.periods.reading_editor(self.a, '2026-01', amend=True).saved_readings
        ordinary, = saved
        self.assertEqual((opened.episode_id, Decimal('110'), 'ordinary', None),
                         (ordinary.episode_id, ordinary.value, ordinary.observation_kind, ordinary.lock_reason))
        self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values('5')),), expected_revision=disabled.revision)
        self.assertEqual(saved, self.periods.reading_editor(self.a, '2026-01', amend=True).saved_readings)

    def test_stale_editor_foreign_inputs_duplicate_endpoints_reject(self):
        self.install(self.a, 'a')
        editor = self.periods.editor(self.a, '2026-01')
        self.add_service(self.a, 'a', 'New')
        with self.assertRaises(HouseholdConflictError):
            self.save_period(editor, (UtilityPeriodInput(self.services[self.a].service_id),))
        editor = self.periods.editor(self.a, '2026-01')
        with self.assertRaises(HouseholdError):
            self.save_period(editor, (UtilityPeriodInput(self.services[self.b].service_id),))
        with self.assertRaises(HouseholdError):
            self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), (HouseholdStreamInput('b', 'foreign', self.values('101')),))
        self.assertEqual(self.periods.list_periods(self.a), ())

    def test_saved_snapshot_and_stale_selection_guard(self):
        self.install(self.a, 'a')
        workflow = DesktopHouseholdWorkflow(self.store, self.periods, clock=lambda: date(2026, 2, 1))
        workflow.select_household(self.a)
        form = workflow.month_form('2026-01')
        workflow.select_household(self.b)
        with self.assertRaises(HouseholdConflictError):
            workflow.submit_month(form, (UtilityPeriodInput(self.services[self.a].service_id),))
        self.save(self.a, '2026-01', '110')
        saved = self.periods.read(self.a, '2026-01')
        with self.assertRaises(HouseholdError):
            self.save(self.a, '2026-01', '120')
        self.assertEqual(self.periods.read(self.a, '2026-01'), saved)

    def test_reporting_month_rollover_rejects_stale_and_older_unpaid_entry(self):
        clock = [datetime(2027, 1, 31, 21, 59, tzinfo=UTC)]
        self.store._desktop_clock = lambda: clock[0]
        workflow = DesktopHouseholdWorkflow(self.store, self.periods, clock=lambda: clock[0])
        workflow.select_household(self.a)
        inputs = (UtilityPeriodInput(self.services[self.a].service_id),)
        retained = workflow.month_form('2026-12')
        for month in ('2026-11', '2027-01', '2027-02'):
            self.assertTrue(workflow.month_form(month).editor.unavailable_reason)
        clock[0] = datetime(2027, 1, 31, 22, 0, tzinfo=UTC)
        with self.assertRaisesRegex(HouseholdError, 'Місяць недоступний'):
            workflow.submit_month(retained, inputs)
        with self.assertRaisesRegex(HouseholdError, 'Місяць недоступний'):
            self.periods.save(retained.editor, inputs)
        self.assertEqual((), self.periods.list_periods(self.a))
        self.assertEqual('2027-01', workflow.submit_month(workflow.month_form('2027-01'), inputs).month)

    def test_initial_save_rejects_backfilled_baseline(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        editor = self.period_editor(self.a, '2026-03')
        episode, = editor.streams[0].episodes
        with self.assertRaisesRegex(HouseholdError, 'Only target-month endpoints'):
            self.save_period(editor, (UtilityPeriodInput(self.services[self.a].service_id),), (
                HouseholdStreamInput('a', episode.episode_id, self.values('120'), '2026-02'),
            ))
        self.assertEqual(self.periods.list_periods(self.a), ('2026-01',))

    def test_missing_meter_supports_provider_snapshot_without_invented_quantity(self):
        editor = self.periods.editor(self.a, '2026-01')
        result = self.save_period(editor, (UtilityPeriodInput(self.services[self.a].service_id, billed=AmountUpdate(Decimal('42'))),))
        charge = result.charges[0]
        self.assertIsNone(charge.calculated)
        self.assertEqual(charge.billed, Decimal('42'))
        self.assertEqual(charge.lines, ())

        from adapters.household_ledger import HouseholdLedger

        self.store._desktop_clock = lambda: date(2026, 2, 12)
        service = self.services[self.a]
        account = self.accounts[self.a].account_id
        disconnect_service(self.store, self.a, service.service_id, '2026-01', expected_revision=service.revision)
        ledger = HouseholdLedger(self.store, self.a)
        with self.assertRaisesRegex(HouseholdError, 'month after closure'):
            ledger.append_payment('2026-01', service.service_id, Decimal(1), '2026-01-31')
        with self.assertRaisesRegex(HouseholdError, 'month after closure'):
            ledger.append_account_payment(account, '2026-01', Decimal(1), '2026-01-31')
        ledger.append_payment('2026-01', service.service_id, Decimal(1), '2026-02-12')
        self.assertEqual('2026-02', list_payments(ledger, account)[0].month)
        self.assertEqual(result, self.periods.read(self.a, '2026-01'))

    def test_native_saved_empty_period_remains_saved(self):
        empty = self.store.create_household('Empty').household_id
        saved = self.save_period(self.periods.editor(empty, '2026-01'), ())
        self.assertEqual(0, saved.revision)
        self.assertEqual(0, self.periods.editor(empty, '2026-01').period_revision)
        with self.assertRaisesRegex(HouseholdError, 'already saved'):
            self.save_period(self.periods.editor(empty, '2026-01'), ())

    def test_charge_scope_normal_nested_invalid_and_exception_rollback(self):
        identity = ((self.a, '2026-01', self.services[self.a].service_id),)
        with self.assertRaises(HouseholdError):
            with charge_write_scope(self.conn, 'period_save', identity):
                pass
        with self.store.transaction(write=True) as conn:
            with charge_write_scope(conn, 'period_save', identity):
                self.assertEqual(conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 1)
                with self.assertRaises(HouseholdError):
                    with charge_write_scope(conn, 'period_save', identity):
                        pass
            self.assertEqual(conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
        for purpose, identities in [('bad', identity), ('period_save', ()), ('period_save', identity + identity), ('period_save', ((self.a, '2026-13', self.services[self.a].service_id),))]:
            with self.assertRaises(HouseholdError):
                with self.store.transaction(write=True) as conn, charge_write_scope(conn, purpose, identities):
                    pass
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            with self.store.transaction(write=True) as conn, charge_write_scope(conn, 'period_save', identity):
                raise RuntimeError('injected')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
