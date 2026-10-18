"""Opt-in pricing of synthetic persisted episode histories."""
import unittest
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import db
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from adapters.sqlite_metering import IncompleteMeterQuantitiesError, SQLiteMetering
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.metering_records import (
    ComponentBinding,
    Household,
    MeteringStorageError,
    ServiceBinding,
)
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
)
from core.services import BillingMode


class MeteringPricingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'pricing.sqlite'
        db.init_db(database=self.path, now=datetime(2026, 8, 1))
        self.factory = db.connection_factory(self.path)
        self.store = SQLiteMetering(self.factory)
        self.store.initialize()
        self.store.create_household(Household('home', 'Home'))
        rates = (TariffRateDefinition('2026-01-01', Decimal('2')),)
        self.definition = UtilityDefinition('sample', 'Sample', BillingMode.METERED,
            channels=(MeterChannelDefinition('water', 'Water', 'm3'),),
            components=(TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, channel_key='water', rates=rates),
                TariffComponentDefinition('drain', 'Drain', ChargeKind.METERED, channel_key='water', rates=rates),
                TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=rates)))
        SQLiteUtilityCatalog(self.factory).save(self.definition)
        self.store.create_stream(MeasurementStream('stream', 'home', (MeasurementChannel('water', 'water', 'm3'), MeasurementChannel('unbound', 'extra', 'm3'))))
        with self.factory() as conn:
            self.ids = [row[0] for row in conn.execute("SELECT id FROM tariff_components WHERE service_key = 'sample' AND charge_kind = 'metered' ORDER BY sort_order")]
        self.binding = ServiceBinding('home', 'sample', None, None, tuple(ComponentBinding(identity, 'stream', 'water') for identity in self.ids))
        self.store.save_service_binding(self.binding, expected=None)

    @staticmethod
    def values(number):
        return (ChannelValue('water', Decimal(number)), ChannelValue('unbound', Decimal('0')))

    def state(self):
        with self.factory() as conn:
            return tuple(conn.iterdump())

    def preview(self, month='2026-06'):
        return SQLiteMetering(self.factory).calculate_service_period('home', month, UtilityPeriodInput('sample'))

    def test_three_episodes_27_provenance_and_read_only_restart(self):
        for revision, identity, opening, closing in ((0, 'old', '1000', '1012'), (2, 'temporary', '50', '57')):
            self.store.install('stream', identity, '2026-06', self.values(opening), expected_revision=revision)
            self.store.remove('stream', identity, '2026-06', self.values(closing), expected_revision=revision + 1)
        self.store.install('stream', 'returned', '2026-06', self.values('1015'), expected_revision=4)
        self.store.save_monthly_reading('stream', 'returned', MonthlyReading('2026-06', (ChannelValue('water', Decimal('1023')),)), expected_revision=5)
        before = self.state()
        result = self.preview()
        self.assertEqual(before, self.state())
        self.assertEqual(result.streams, (self.store.load_stream('stream'),))
        self.assertEqual(result.streams[0].revision, 6)
        self.assertEqual(result.binding, self.binding)
        self.assertEqual(result.metered_quantities, (NamedValue('supply', Decimal('27')), NamedValue('drain', Decimal('27'))))
        assert result.calculation is not None
        self.assertEqual(result.calculation.total, Decimal('110'))
        self.assertEqual(len(result.calculation.lines), 3)
        self.assertIsNone(result.consumptions[0].channels[1].quantity)
        with self.assertRaises(FrozenInstanceError):
            result.month = '2026-07'  # pyright: ignore[reportAttributeAccessIssue]

    def test_removal_retains_quantity_then_zero_and_legacy_equivalence(self):
        self.store.install('stream', 'old', '2026-06', self.values('10'), expected_revision=0)
        self.store.remove('stream', 'old', '2026-06', self.values('37'), expected_revision=1)
        result = self.preview()
        legacy = calculate_utility_period('2026-06', result.definition, UtilityPeriodInput('sample', (NamedValue('water', Decimal('37')),)), (NamedValue('water', Decimal('10')),))
        self.assertEqual(result.calculation, legacy)
        following = self.preview('2026-07')
        assert following.calculation is not None
        self.assertEqual(following.calculation.total, Decimal('2'))

    def test_incomplete_has_original_diagnostics_and_no_writes(self):
        self.store.install('stream', 'old', '2026-06', self.values('10'), expected_revision=0)
        before = self.state()
        with self.assertRaises(IncompleteMeterQuantitiesError) as caught:
            self.preview()
        self.assertEqual(caught.exception.consumptions, (self.store.calculate_monthly_consumption('stream', '2026-06'),))
        self.assertEqual(caught.exception.consumptions[0].missing_endpoints[0].episode_id, 'old')
        self.assertEqual(before, self.state())

    def test_one_connection_transaction_and_one_load_per_shared_stream(self):
        statements = []
        openings = []
        @contextmanager
        def factory():
            openings.append(1)
            with self.factory() as conn:
                conn.set_trace_callback(statements.append)
                yield conn
        with patch.object(SQLiteMetering, '_load', wraps=SQLiteMetering._load) as load:
            SQLiteMetering(factory).calculate_service_period('home', '2026-06', UtilityPeriodInput('sample'))
        self.assertEqual(len(openings), 1)
        self.assertEqual(load.call_count, 1)
        self.assertEqual(statements[0], 'BEGIN')
        self.assertEqual(statements[-1], 'COMMIT')
        self.assertTrue(all(statement.lstrip().startswith('SELECT') for statement in statements[1:-1]))

    def test_missing_identities_and_ambiguous_readings_reject(self):
        for household, service in (('missing', 'sample'), ('home', 'missing'), ('home', 'gas')):
            with self.assertRaises(MeteringStorageError):
                self.store.calculate_service_period(household, '2026-06', UtilityPeriodInput(service))
        with self.assertRaises(PeriodCalculationError):
            self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('sample', (NamedValue('water', None),)))

    def test_persisted_binding_revalidation(self):
        mutations = (
            "DELETE FROM metering_component_bindings WHERE component_id = %d" % self.ids[0],
            "UPDATE tariff_components SET active = 0 WHERE id = %d" % self.ids[0],
            "UPDATE tariff_components SET charge_kind = 'fixed' WHERE id = %d" % self.ids[0],
            "UPDATE meter_channels SET active = 0 WHERE service_key = 'sample'",
            "UPDATE meter_channels SET unit = 'wrong' WHERE service_key = 'sample'",
            "UPDATE meter_channels SET service_key = 'gas' WHERE service_key = 'sample'",
            "UPDATE metering_streams SET household_id = 'other' WHERE stream_id = 'stream'",
            "UPDATE metering_component_bindings SET channel_id = 'unbound' WHERE component_id = %d" % self.ids[0],
        )
        self.store.create_household(Household('other', 'Other'))
        for sql in mutations:
            with self.subTest(sql=sql):
                with self.factory() as conn:
                    conn.execute('BEGIN')
                    conn.execute(sql)
                    # Route the public operation to this synthetic uncommitted state.
                    @contextmanager
                    def factory():
                        yield conn
                    store = SQLiteMetering(factory)
                    with patch.object(store, '_transaction', factory):
                        with self.assertRaises(MeteringStorageError):
                            store.calculate_service_period('home', '2026-06', UtilityPeriodInput('sample'))
                    conn.rollback()

    def test_billed_only_and_no_constructor_initialization(self):
        definition = replace(self.definition, billing_mode=BillingMode.BILLED_ONLY, components=(), channels=())
        # A separate service avoids changing historically referenced components.
        definition = replace(definition, key='provider', account_key='provider', reading_account_key='provider')
        SQLiteUtilityCatalog(self.factory).save(definition)
        self.store.save_service_binding(ServiceBinding('home', 'provider', None, None, ()), expected=None)
        before = self.state()
        result = self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('provider'))
        self.assertIsNone(result.calculation)
        self.assertEqual(result.streams, ())
        self.assertEqual(before, self.state())

    def test_day_night_distinct_and_explicit_shared_source_across_distinct_channels(self):
        rates = (TariffRateDefinition('2026-01-01', Decimal('3')),)
        definition = UtilityDefinition('zones', 'Zones', BillingMode.METERED,
            channels=(MeterChannelDefinition('day', 'Day', 'm3'), MeterChannelDefinition('night', 'Night', 'm3')),
            components=(TariffComponentDefinition('day', 'Day', ChargeKind.METERED, channel_key='day', rates=rates),
                TariffComponentDefinition('night', 'Night', ChargeKind.METERED, channel_key='night', rates=(TariffRateDefinition('2026-01-01', Decimal('1')),))))
        SQLiteUtilityCatalog(self.factory).save(definition)
        with self.factory() as conn:
            ids = [row[0] for row in conn.execute("SELECT id FROM tariff_components WHERE service_key = 'zones' ORDER BY sort_order")]
        binding = ServiceBinding('home', 'zones', None, None, (ComponentBinding(ids[0], 'stream', 'water'), ComponentBinding(ids[1], 'stream', 'unbound')))
        self.store.save_service_binding(binding, expected=None)
        self.store.install('stream', 'meter', '2026-06', self.values('10'), expected_revision=0)
        self.store.save_monthly_reading('stream', 'meter', MonthlyReading('2026-06', (ChannelValue('water', Decimal('37')), ChannelValue('unbound', Decimal('9')))), expected_revision=1)
        result = self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('zones'))
        assert result.calculation is not None
        self.assertEqual([line.amount for line in result.calculation.lines], [Decimal('81'), Decimal('9')])
        shared = replace(binding, components=(binding.components[0], ComponentBinding(ids[1], 'stream', 'water')))
        self.store.save_service_binding(shared, expected=binding)
        result = self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('zones'))
        assert result.calculation is not None
        self.assertEqual([line.amount for line in result.calculation.lines], [Decimal('81'), Decimal('27')])

    def test_duplicate_and_unknown_binding_fail_without_fallback(self):
        for components in ((self.binding.components[0], self.binding.components[0]), (ComponentBinding(999999, 'stream', 'water'),)):
            with self.subTest(components=components), patch.object(self.store, '_binding', return_value=replace(self.binding, components=components)):
                with self.assertRaises(MeteringStorageError):
                    self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('sample'))

    def test_account_household_revalidated(self):
        from core.metering_records import Supplier, SupplierAccount
        self.store.create_household(Household('other', 'Other'))
        self.store.create_supplier(Supplier('supplier', 'Supplier'))
        self.store.create_supplier_account(SupplierAccount('account', 'other', 'supplier', '123'))
        for role in ('payment_supplier_account_id', 'submission_supplier_account_id'):
            binding = replace(self.binding, **{role: 'account'})
            with patch.object(self.store, '_binding', return_value=binding), self.assertRaises(MeteringStorageError):
                self.store.calculate_service_period('home', '2026-06', UtilityPeriodInput('sample'))

    def test_provider_amount_and_payment_remain_independent_of_incomplete_measurements(self):
        from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
        from adapters.sqlite_account_ledger import SQLiteAccountLedger
        from core.period_workflow import AmountUpdate
        self.store.install('stream', 'meter', '2026-06', self.values('10'), expected_revision=0)
        with self.assertRaises(IncompleteMeterQuantitiesError):
            self.preview()
        SQLiteNormalizedPeriodWorkflow(self.factory).save('2026-06', (
            UtilityPeriodInput('sample', billed=AmountUpdate(Decimal('123.45'))),))
        SQLiteAccountLedger(self.factory).append_payment('2026-06', 'sample', Decimal('123.45'), '2026-06-30')
        with self.factory() as conn:
            self.assertEqual(conn.execute("SELECT billed FROM charges WHERE period = '2026-06' AND service_key = 'sample'").fetchone()[0], '123.45')
            self.assertEqual(conn.execute("SELECT amount FROM account_payments WHERE period = '2026-06' AND account_key = 'sample'").fetchone()[0], '123.45')
        before = self.state()
        with self.assertRaises(IncompleteMeterQuantitiesError):
            self.preview()
        self.assertEqual(self.state(), before)
