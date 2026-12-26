"""Literal public-boundary oracles for explicit agreements and shared sources."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import db_households
import db_metering
import db_utility_configuration as configuration
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.household_tariffs import HouseholdTariffs
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.collection import (
    assert_stream_mutable,
    stream_collecting,
)
from application.catalogue_storage import (
    CatalogServiceCommand,
)
from application.desktop.household_contract import SharedRateEdit
from application.household_storage import (
    HouseholdStreamInput,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    MeasurementBinding,
    MeterCapability,
)
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
from core.period_workflow import UtilityPeriodInput
from core.service_catalogue import (
    CatalogService,
    ProviderOffering,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
)
from db_migrations import _create_schema
from tests.household_records import (
    add_named_meter,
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
from tests.test_household_periods import reporting_day


class UtilityConfigurationPeriodTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)
        @contextmanager
        def factory():
            yield self.conn
        self.store = SQLiteHouseholds(factory)
        self.periods = HouseholdPeriods(self.store)
        self.meters = HouseholdMetering(self.store, lambda: date(2026, 2, 15))
        self.h = self.store.create_household('Home').household_id
        self.provider = self.store.create_supplier('Provider').supplier_id
        external = self.store.create_supplier_account(self.h, self.provider, '123')
        self.account = self.store.create_account(self.h, 'Water account', external.supplier_account_id)
        create_service_type(self.store, ServiceType('water-type', 'Water', 'volume'))
        create_provider_offering(self.store, ProviderOffering('offer', self.provider, 'water-type'))
        self.catalog('water-catalog')
        for stream in ('cold', 'hot', 'unused'):
            create_stream(self.meters, MeasurementStream(stream, self.h, (MeasurementChannel('main', 'main', 'м³'),)))
        self.plan('water-plan', [('supply', '2', ('cold',)), ('drainage', '3', ('cold', 'hot')), ('fixed', '4', ())])
        self.service = self.agreement('water-plan', [('supply', ('cold',)), ('drainage', ('cold', 'hot'))])

    def plan(self, identity, components):
        definitions, roles = [], []
        for key, rate, sources in components:
            kind = ChargeKind.METERED if sources else ChargeKind.FIXED
            definitions.append(TariffComponentDefinition(key, key, kind, 'м³' if sources else '', key if sources else None, (TariffRateDefinition('2026-01-01', Decimal(rate)),)))
            if sources:
                roles.append(TariffMeasurementRole(key, key, 'м³'))
        create_offered_plan(self.store, TariffPlan(identity, 'offer', identity, tuple(definitions), tuple(roles)))

    def catalogue_meter(self, identity, catalog, channels):
        stream = MeasurementStream(identity, self.h, channels)
        add_named_meter(self.meters, stream, identity, catalog)

    def catalogue_water_setup(self, supply=('catalogue-cold',), drainage=('catalogue-cold',), month='2026-01'):
        role = TariffMeasurementRole('water:1', 'Water', 'м³')
        components = (
            TariffComponentDefinition(key, key, ChargeKind.METERED, 'м³', role.role_key,
                                      (TariffRateDefinition('2026-01-01', Decimal(rate)),))
            for key, rate in (('supply', '2'), ('drainage', '3'))
        )
        create_offered_plan(self.store, TariffPlan('catalogue-water', 'offer', 'Water', tuple(components), (role,)))
        self.map_plan('catalogue-water', 'water-catalog')
        for identity in ('catalogue-cold', 'catalogue-hot'):
            self.catalogue_meter(identity, 'water-catalog', (MeasurementChannel('1', '1', '—'),))
        bindings = tuple(
            MeasurementBinding('prepared', key, role.role_key, month,
                               tuple(MeterCapability(identity, '1', 'м³') for identity in streams),
                               'single' if len(streams) == 1 else 'SUM')
            for key, streams in (('supply', supply), ('drainage', drainage))
        )
        return OfferedService(self.h, 'water-type', 'offer', 'catalogue-water',
                                     self.account.account_id, month, 'Water', bindings)

    def catalog(self, identity):
        command = CatalogServiceCommand(CatalogService(identity, identity))
        self.store.save_catalog_service_with_providers(command, (self.provider,), ())

    def map_plan(self, plan, catalog):
        self.conn.execute('UPDATE utility_plan_metadata SET catalog_service_id=? WHERE plan_id=?', (catalog, plan))
        self.conn.commit()

    def agreement(self, plan, components, month='2026-01'):
        bindings = tuple(MeasurementBinding('prepared', key, key, month, tuple(MeterCapability(s, 'main', 'м³') for s in streams), 'single' if len(streams) == 1 else 'SUM') for key, streams in components)
        return create_offered_service(self.store, OfferedService(self.h, 'water-type', 'offer', plan, self.account.account_id, month, plan, bindings))

    @staticmethod
    def values(value):
        return (ChannelValue('main', Decimal(value)),)

    def install(self):
        for stream in ('cold', 'hot'):
            self.meters.commit(self.meters.prepare(self.h, stream, 'install'), self.values('100'))

    def save_period(self, editor, inputs, readings=()):
        with patch.object(self.periods.households, '_desktop_clock', lambda: reporting_day(editor.month)):
            return self.periods.save(editor, inputs, readings)

    def save(self, month, values=None):
        editor = self.periods.editor(self.h, month)
        readings = tuple(HouseholdStreamInput(s.stream.stream_id, next(e.episode_id for e in s.episodes if e.closing is None), self.values(values[s.stream.stream_id])) for s in editor.streams) if values else ()
        return self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)

    def snapshot(self):
        return tuple(self.conn.iterdump())

    def test_literal_sum_shared_account_frozen_history_payment_and_correction(self):
        self.plan('second', [('cold', '1', ('cold',))])
        self.agreement('second', [('cold', ('cold',))])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_component_bindings').fetchone()[0], 0)
        self.install()
        saved = self.save('2026-01', {'cold': '105', 'hot': '103'})
        charges = {c.plan_id: c for c in saved.charges}
        self.assertEqual(charges['water-plan'].calculated, Decimal('38'))
        self.assertEqual({line.component_key: line.amount for line in charges['water-plan'].lines}, {'supply': Decimal('10'), 'drainage': Decimal('24'), 'fixed': Decimal('4')})
        self.assertEqual(charges['second'].calculated, Decimal('5'))
        ledger = HouseholdLedger(self.store, self.h)
        self.assertEqual(ledger.get(self.account.account_id).periods[0].amount, Decimal('43'))
        payload = json.loads(charges['water-plan'].provenance)
        self.assertEqual((payload['provider_id'], payload['billing_method'], payload['catalog_service_id']), (self.provider, 'metered', None))
        self.assertEqual(self.conn.execute('SELECT DISTINCT payload_version FROM household_charge_provenance').fetchone()[0], 3)
        reader = HouseholdPeriodReader(self.periods, self.h)
        details = reader.get_period_details('2026-01')
        assert details is not None
        self.assertEqual(details.calculated_total, Decimal('43'))
        # Restart readers without initialization or read-time repair.
        self.assertEqual(HouseholdPeriods(SQLiteHouseholds(self.store.connection_factory)).read(self.h, '2026-01'), saved)
        tariffs = HouseholdTariffs(self.store, lambda: date(2026, 2, 15))
        context = HouseholdContext('household', self.h, 1)
        preview = tariffs.preview(context, 'water-plan', 0, (SharedRateEdit('drainage', '2026-01-01', Decimal('4')),))
        tariffs.confirm(context, preview.token, True)
        corrected = self.periods.read(self.h, '2026-01')
        self.assertEqual(next(c for c in corrected.charges if c.plan_id == 'water-plan').calculated, Decimal('46'))
        editor = self.periods.reading_editor(self.h, '2026-01', amend=True)
        hot = next(reading for reading in editor.saved_readings if reading.stream_id == 'hot')
        assert hot.episode_id is not None
        with patch.object(self.store, '_desktop_clock', lambda: date(2026, 2, 15)):
            amended = self.periods.amend(editor, (HouseholdStreamInput('hot', hot.episode_id, self.values('104')),))
        self.assertEqual({'water-plan': Decimal(50), 'second': Decimal(5)},
                         {charge.plan_id: charge.calculated for charge in amended.charges})
        self.assertEqual(next(c for c in corrected.charges if c.plan_id == 'second'),
                         next(c for c in amended.charges if c.plan_id == 'second'))
        ledger.append_account_payment(self.account.account_id, '2026-01', Decimal('55'), '2026-02-01')
        self.assertEqual(ledger.get(self.account.account_id).periods[0].amount, Decimal('55'))
        self.assertEqual(len(list_payments(ledger, self.account.account_id)), 1)

    def test_explicit_final_closure_empty_gap_resume_equal_and_lower(self):
        self.install()
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        self.assertTrue(all(s.episodes[0].closing is None for s in list_streams(self.meters, self.h) if s.episodes))
        saved = self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.assertEqual(self.save('2026-02').charges, ())
        expected = self.meters.prepare_resume(self.h, disabled.service_id, '2026-03')
        self.assertEqual(expected.required_opening_stream_ids, ('cold', 'hot'))
        before = self.snapshot()
        for openings in ((), (('cold', self.values('105')),), (('cold', self.values('105')), ('hot', self.values('3')), ('unused', self.values('1'))), (('cold', self.values('105')), ('cold', self.values('105')))):
            with self.assertRaises(HouseholdError):
                self.meters.commit_resume(expected, openings)
            self.assertEqual(self.snapshot(), before)
        self.meters.commit_resume(expected, (('cold', self.values('105')), ('hot', self.values('3'))))
        result = self.save('2026-03', {'cold': '110', 'hot': '6'})
        self.assertEqual(result.charges[0].calculated, Decimal('38'))
        for snapshot in list_streams(self.meters, self.h):
            if snapshot.stream.stream_id == 'unused':
                continue
            self.assertEqual([e.opening.month for e in snapshot.episodes], ['2026-01', '2026-03'])
            assert snapshot.episodes[0].closing is not None
            self.assertEqual(snapshot.episodes[0].closing.month, '2026-01')
        self.assertEqual(self.periods.read(self.h, '2026-01'), saved)

    def test_explicit_sharing_and_contiguous_resumption(self):
        other = self.agreement('water-plan', [('supply', ('cold',)), ('drainage', ('cold', 'hot'))])
        self.install()
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.assertTrue(all(s.episodes[0].closing is None for s in list_streams(self.meters, self.h) if s.episodes))
        other = disconnect_service(self.store, self.h, other.service_id, '2026-01', expected_revision=0)
        prepared = self.meters.prepare_resume(self.h, disabled.service_id, '2026-02')
        self.assertEqual(prepared.required_opening_stream_ids, ())
        self.meters.commit_resume(prepared, ())
        prepared = self.meters.prepare_resume(self.h, other.service_id, '2026-02')
        self.assertEqual(prepared.required_opening_stream_ids, ())
        self.meters.commit_resume(prepared, ())
        self.save('2026-02', {'cold': '110', 'hot': '106'})
        self.assertEqual([len(s.episodes) for s in list_streams(self.meters, self.h) if s.episodes], [1, 1])

    def test_stale_inactive_future_consumer_and_stream_revision(self):
        other = self.agreement('water-plan', [('supply', ('cold',)), ('drainage', ('cold', 'hot'))], '2026-05')
        prepared = self.meters.prepare(self.h, 'cold', 'install')
        disconnect_service(self.store, self.h, other.service_id, '2026-06', expected_revision=0)
        before = self.snapshot()
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit(prepared, self.values('100'))
        self.assertEqual(self.snapshot(), before)
        self.install()
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        prepared = self.meters.prepare_resume(self.h, disabled.service_id, '2026-03')
        self.conn.execute("UPDATE metering_streams SET revision=revision+1 WHERE stream_id='hot'")
        self.conn.commit()
        before = self.snapshot()
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit_resume(prepared, (('cold', self.values('1')), ('hot', self.values('1'))))
        self.assertEqual(self.snapshot(), before)

    def test_activity_and_late_period_closure_rollback(self):
        self.install()
        original = configuration.sync_service
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('after activity projection')
        before = self.snapshot()
        with patch.object(configuration, 'sync_service', side_effect=fail):
            with self.assertRaises(RuntimeError):
                disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        self.assertEqual(before, self.snapshot())
        disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        before = self.snapshot()
        real = self.periods.metering.close_dormant
        def late(*args):
            real(*args)
            raise RuntimeError('after endpoint charge closure')
        with patch.object(self.periods.metering, 'close_dormant', side_effect=late):
            with self.assertRaises(RuntimeError):
                self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.save('2026-01', {'cold': '105', 'hot': '103'}).charges[0].calculated, Decimal('38'))
        self.assertEqual(list(self.conn.execute('PRAGMA foreign_key_check')), [])

    def source_boundary(self, month, stream):
        # Synthetic complete future configuration: production source editing is I4.
        for component in ('supply', 'drainage'):
            self.conn.execute("INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,'single','explicit')", (self.h, self.service.service_id, component, month, component))
            self.conn.execute('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)', (self.service.service_id, component, month, stream, 'main'))
        self.conn.commit()

    def test_dated_membership_frozen_guard_and_no_automatic_opening(self):
        self.install()
        saved = self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.source_boundary('2026-03', 'unused')
        self.assertEqual(tuple(s.stream.stream_id for s in self.periods.editor(self.h, '2026-02').streams), ('cold', 'hot'))
        self.assertEqual(tuple(s.stream.stream_id for s in self.periods.editor(self.h, '2026-03').streams), ('unused',))
        self.assertFalse(stream_collecting(self.conn, self.h, 'cold', '2026-03'))
        self.assertEqual(self.periods.editor(self.h, '2026-03').streams[0].episodes, ())
        with self.store.transaction() as conn:
            with self.assertRaisesRegex(HouseholdError, 'immutable'):
                assert_stream_mutable(conn, self.h, 'cold', '2026-01')
        self.assertEqual(self.periods.read(self.h, '2026-01'), saved)
        details = HouseholdPeriodReader(self.periods, self.h).get_period_details('2026-01')
        assert details is not None
        self.assertEqual(details.calculated_total, Decimal('38'))

    def test_mixed_legacy_consumer_and_two_gapped_explicit_resumptions(self):
        legacy_plan = self.store.create_plan('water', 'Legacy water', self.provider, {key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        legacy = create_preset_service(self.store, self.h, 'water', 'Legacy', '2026-01', self.account.account_id, legacy_plan.plan_id, bindings=(('supply', 'cold', 'main'), ('drainage', 'cold', 'main')))
        other = self.agreement('water-plan', [('supply', ('cold',)), ('drainage', ('cold', 'hot'))])
        self.install()
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        other = disconnect_service(self.store, self.h, other.service_id, '2026-01', expected_revision=0)
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        streams = {s.stream.stream_id: s for s in list_streams(self.meters, self.h)}
        self.assertIsNone(streams['cold'].episodes[0].closing)
        self.assertIsNotNone(streams['hot'].episodes[0].closing)
        disconnect_service(self.store, self.h, legacy.service_id, '2026-01', expected_revision=0)
        prepared = self.meters.prepare_resume(self.h, disabled.service_id, '2026-03')
        self.assertEqual(prepared.required_opening_stream_ids, ('cold', 'hot'))
        self.meters.commit_resume(prepared, (('cold', self.values('1')), ('hot', self.values('1'))))
        prepared = self.meters.prepare_resume(self.h, other.service_id, '2026-03')
        self.assertEqual(prepared.required_opening_stream_ids, ())
        self.meters.commit_resume(prepared, ())
        self.assertEqual([len(s.episodes) for s in list_streams(self.meters, self.h) if s.episodes], [2, 2])

    def test_paid_selection_is_source_specific_and_saved_v1_guard_is_frozen(self):
        # Payment advances an explicit consumer's selection even without an episode.
        ledger = HouseholdLedger(self.store, self.h)
        ledger.append_account_payment(self.account.account_id, '2026-01', Decimal('1'), '2026-02-01')
        self.assertEqual(self.meters.prepare(self.h, 'cold', 'install').operation_month, '2026-02')
        # An unrelated stream on the same account has no source participation.
        with self.assertRaisesRegex(HouseholdError, 'inactive'):
            self.meters.prepare(self.h, 'unused', 'install')
        # Create and save a legacy snapshot, then move its current bindings using a
        # synthetic future configuration. Native v1 still protects its old source.
        legacy_plan = self.store.create_plan('water', 'Legacy', self.provider, {key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        legacy = create_preset_service(self.store, self.h, 'water', 'Legacy', '2026-01', self.account.account_id, legacy_plan.plan_id, bindings=(('supply', 'unused', 'main'), ('drainage', 'unused', 'main')))
        for stream in ('cold', 'hot', 'unused'):
            self.meters.commit(self.meters.prepare(self.h, stream, 'install'), self.values('100'))
        saved = self.save('2026-02', {'cold': '105', 'hot': '103', 'unused': '107'})
        charge = next(c for c in saved.charges if c.service_id == legacy.service_id)
        self.assertEqual(charge.calculated, Decimal('15'))
        self.conn.execute("UPDATE household_component_bindings SET stream_id='cold' WHERE service_id=?", (legacy.service_id,))
        self.conn.commit()
        with self.store.transaction() as conn:
            with self.assertRaisesRegex(HouseholdError, 'immutable'):
                assert_stream_mutable(conn, self.h, 'unused', '2026-02')
        self.assertEqual(self.periods.read(self.h, '2026-02'), saved)

    def test_dated_source_boundary_is_last_active_event_and_stales_preparation(self):
        self.install()
        prepared = self.meters.prepare(self.h, 'cold', 'remove')
        self.source_boundary('2026-02', 'unused')
        before = self.snapshot()
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit(prepared, self.values('105'))
        self.assertEqual(self.snapshot(), before)
        self.save('2026-01', {'cold': '105', 'hot': '103'})
        # At April the old source returns after a gap. The February source boundary,
        # rather than an activity event, determines January's final collection.
        self.source_boundary('2026-04', 'cold')
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-03', expected_revision=0)
        prepared = self.meters.prepare_resume(self.h, disabled.service_id, '2026-04')
        self.assertEqual(prepared.required_opening_stream_ids, ('cold',))
        self.meters.commit_resume(prepared, (('cold', self.values('2')),))
        snapshot = next(s for s in list_streams(self.meters, self.h) if s.stream.stream_id == 'cold')
        self.assertEqual(len(snapshot.episodes), 2)
        self.assertEqual(snapshot.episodes[1].opening.month, '2026-04')

    def test_one_two_three_zone_tariffs_and_distinct_gas_accounts(self):
        self.install()
        create_service_type(self.store, ServiceType('electric', 'Electricity', 'energy'))
        create_provider_offering(self.store, ProviderOffering('electric-offer', self.provider, 'electric'))
        self.catalog('electric-catalog')
        identities = {}
        for count in (1, 2, 3):
            channels = tuple(MeasurementChannel(str(i), str(i), '—') for i in range(1, count + 1))
            self.catalogue_meter(f'zone-{count}', 'electric-catalog', channels)
            roles = tuple(TariffMeasurementRole(f'electric:{i}', f'Zone {i}', 'kWh') for i in range(1, count + 1))
            components = tuple(TariffComponentDefinition(r.role_key, r.title, ChargeKind.METERED, 'kWh', r.role_key, (TariffRateDefinition('2026-01-01', Decimal(i)),)) for i, r in enumerate(roles, 1))
            create_offered_plan(self.store, TariffPlan(f'electric-{count}', 'electric-offer', 'Electricity', components, roles))
            self.map_plan(f'electric-{count}', 'electric-catalog')
            bindings = tuple(MeasurementBinding('prepared', r.role_key, r.role_key, '2026-01', (MeterCapability(f'zone-{count}', str(i), 'kWh'),)) for i, r in enumerate(roles, 1))
            agreement = create_offered_service(self.store, OfferedService(self.h, 'electric', 'electric-offer', f'electric-{count}', self.account.account_id, '2026-01', f'{count} zones', bindings))
            identities[count] = agreement.service_id
            self.meters.commit(self.meters.prepare(self.h, f'zone-{count}', 'install'),
                               tuple(ChannelValue(channel.channel_id, Decimal(100)) for channel in channels))
        editor = self.periods.editor(self.h, '2026-01')
        readings = tuple(HouseholdStreamInput(s.stream.stream_id, s.episodes[0].episode_id, tuple(ChannelValue(str(zone), Decimal(100 + 2 * zone)) for zone in range(1, i + 1))) for i in (1, 2, 3) for s in editor.streams if s.stream.stream_id == f'zone-{i}')
        readings += tuple(HouseholdStreamInput(s.stream.stream_id, s.episodes[0].episode_id, self.values('100')) for s in editor.streams if s.stream.stream_id in ('cold', 'hot'))
        saved = self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)
        amounts = {c.service_id: c.calculated for c in saved.charges}
        self.assertEqual([amounts[identities[i]] for i in (1, 2, 3)], [Decimal('2'), Decimal('10'), Decimal('28')])
        create_service_type(self.store, ServiceType('gas-type', 'Gas', 'volume'))
        create_provider_offering(self.store, ProviderOffering('gas-offer', self.provider, 'gas-type'))
        self.catalog('gas-catalog')
        supplier_account = self.store.create_supplier_account(self.h, self.provider, 'gas separate')
        second = self.store.create_account(self.h, 'Distribution', supplier_account.supplier_account_id)
        for key, account, price in (('consumption', self.account, '7'), ('distribution', second, '3')):
            component = TariffComponentDefinition(key, key, ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal(price)),))
            create_offered_plan(self.store, TariffPlan(key, 'gas-offer', key, (component,)))
            self.map_plan(key, 'gas-catalog')
            create_offered_service(self.store, OfferedService(self.h, 'gas-type', 'gas-offer', key, account.account_id, '2026-02', key, ()))
        editor = self.periods.editor(self.h, '2026-02')
        readings = tuple(HouseholdStreamInput(s.stream.stream_id, s.episodes[0].episode_id, tuple(ChannelValue(channel.channel_id, Decimal(110)) for channel in s.stream.channels)) for s in editor.streams if s.stream.stream_id.startswith('zone-'))
        readings += tuple(HouseholdStreamInput(s.stream.stream_id, s.episodes[0].episode_id, self.values('100')) for s in editor.streams if s.stream.stream_id in ('cold', 'hot'))
        saved = self.save_period(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)
        gas = {c.plan_id: (c.account_id, c.calculated) for c in saved.charges if c.plan_id in ('consumption', 'distribution')}
        self.assertEqual(gas, {'consumption': (self.account.account_id, Decimal('7')), 'distribution': (second.account_id, Decimal('3'))})
        ledger = HouseholdLedger(self.store, self.h)
        ledger.append_account_payment(second.account_id, '2026-02', Decimal('3'), '2026-02-20')
        self.assertEqual(ledger.get(second.account_id).balance, Decimal('0'))
        self.assertEqual(ledger.get(self.account.account_id).balance, Decimal('-115'))

    def test_same_initial_boundary_deactivation_needs_no_prior_sources(self):
        changed = self.store.set_activity(self.h, self.service.service_id, '2026-01', False, expected_revision=0)
        self.assertEqual(self.periods.editor(self.h, '2026-01').streams, ())
        self.store.set_activity(self.h, changed.service_id, '2026-01', True, expected_revision=changed.revision)
        self.assertEqual(tuple(s.stream.stream_id for s in self.periods.editor(self.h, '2026-01').streams), ('cold', 'hot'))

    def test_disk_reopen_preserves_episodes_markers_and_frozen_facts(self):
        self.install()
        disabled = disconnect_service(self.store, self.h, self.service.service_id, '2026-01', expected_revision=0)
        saved = self.save('2026-01', {'cold': '105', 'hot': '103'})
        self.meters.commit_resume(self.meters.prepare_resume(self.h, disabled.service_id, '2026-03'), (('cold', self.values('1')), ('hot', self.values('1'))))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'synthetic.sqlite'
            with sqlite3.connect(target) as destination:
                self.conn.backup(destination)
            @contextmanager
            def factory():
                connection = sqlite3.connect(target)
                try:
                    yield connection
                finally:
                    connection.close()
            reopened = SQLiteHouseholds(factory)
            self.assertEqual(reopened.resolve_service(self.h, self.service.service_id, '2026-03'), self.store.resolve_service(self.h, self.service.service_id, '2026-03'))
            self.assertEqual(HouseholdPeriods(reopened).read(self.h, '2026-01'), saved)
            snapshots = list_streams(HouseholdMetering(reopened), self.h)
            self.assertEqual([len(s.episodes) for s in snapshots if s.episodes], [2, 2])
            with reopened.transaction() as conn:
                self.assertEqual(tuple(tuple(r) for r in conn.execute('SELECT stream_id,last_active_month,dormant_after_month FROM household_stream_collection ORDER BY stream_id')), (('cold', '2026-03', None), ('hot', '2026-03', None)))
                self.assertEqual(list(conn.execute('PRAGMA foreign_key_check')), [])

    def test_public_workflow_resolution_inactive_archive_and_read_only(self):
        from application.desktop.household_workflow import DesktopHouseholdWorkflow
        workflow = DesktopHouseholdWorkflow(self.store, self.periods, self.meters)
        workflow.select_household(self.h)
        before = self.snapshot()
        resolved = self.store.resolve_service(self.h, self.service.service_id, '2026-01')
        self.assertEqual(workflow.resolve_service(self.service.service_id, '2026-01'), resolved)
        self.assertEqual(self.periods.editor(self.h, '2026-01').services, (resolved,))
        assert resolved.plan is not None
        self.assertEqual((resolved.service.service_id, resolved.assignment.account_id, resolved.plan.plan_id, resolved.activity.active), (self.service.service_id, self.account.account_id, 'water-plan', True))
        self.assertEqual([(b.component_key, b.stream_id, b.channel_id) for b in resolved.bindings], [('drainage', 'cold', 'main'), ('drainage', 'hot', 'main'), ('supply', 'cold', 'main')])
        assert resolved.measurement_bindings is not None
        self.assertEqual([(b.component_key, b.operation, tuple(s.stream_id for s in b.sources)) for b in resolved.measurement_bindings], [('drainage', 'SUM', ('cold', 'hot')), ('supply', 'single', ('cold',))])
        form = workflow.disconnection_form(self.service.service_id, '2026-01')
        self.assertEqual(before, self.snapshot())
        workflow.submit_activity(form)
        resolved = workflow.resolve_service(self.service.service_id, '2026-02')
        self.assertFalse(resolved.activity.active)
        self.assertEqual(self.periods.editor(self.h, '2026-02').services, ())
        self.assertTrue(workflow.activity_form(self.service.service_id, '2026-02', active=True).active)
        catalogue = self.catalogue_water_setup()
        self.conn.execute("UPDATE utility_service_types SET archived=1 WHERE service_type_id='water-type'")
        self.conn.execute("UPDATE utility_provider_offerings SET active=0 WHERE offering_id='offer'")
        self.conn.commit()
        before = self.snapshot()
        self.assertEqual(self.store.resolve_service(self.h, self.service.service_id, '2026-02'), resolved)
        self.assertEqual(before, self.snapshot())
        for month in ('wrong', '2025-12'):
            with self.assertRaises(HouseholdError):
                self.store.resolve_service(self.h, self.service.service_id, month)
        foreign = self.store.create_household('Foreign').household_id
        with self.assertRaises(HouseholdError):
            self.store.resolve_service(foreign, self.service.service_id, '2026-01')
        # Legacy labels do not control canonical availability.
        self.assertEqual('water-catalog', create_offered_service(self.store, catalogue).catalog_service_id)

    def test_public_and_period_reject_corrupt_ownership_without_repair(self):
        mutations = (
            "UPDATE household_plans SET supplier_id='{other_provider}' WHERE plan_id='water-plan'",
            "UPDATE utility_source_terms SET stream_id='foreign-stream' WHERE stream_id='cold'",
            "DELETE FROM utility_source_terms WHERE component_key='supply'",
            "UPDATE utility_measurement_bindings SET role_key='missing' WHERE component_key='supply'",
            "DELETE FROM utility_plan_roles WHERE role_key='supply'",
            "UPDATE utility_measurement_bindings SET operation='unsupported' WHERE component_key='supply'",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.setUp()
                foreign = self.store.create_household('Foreign').household_id
                provider = self.store.create_supplier('Other').supplier_id
                external = self.store.create_supplier_account(foreign, provider, 'Other')
                account = self.store.create_account(foreign, 'Foreign', external.supplier_account_id)
                create_provider_offering(self.store, ProviderOffering('other-offer', provider, 'water-type'))
                self.plan('other-plan', [('fixed', '4', ())])
                create_stream(self.meters, MeasurementStream('foreign-stream', foreign, (MeasurementChannel('main', 'main', 'м³'),)))
                self.conn.execute('PRAGMA ignore_check_constraints=ON')
                self.conn.execute(mutation.format(foreign=foreign, home=self.h, foreign_account=account.account_id, other_plan='other-plan', other_offer='other-offer', other_provider=provider, service=self.service.service_id))
                self.conn.commit()
                before = self.snapshot()
                for read in (lambda: self.store.resolve_service(self.h, self.service.service_id, '2026-01'), lambda: self.periods.editor(self.h, '2026-01')):
                    with self.assertRaises(HouseholdError):
                        read()
                    self.assertEqual(before, self.snapshot())

    def test_legacy_explicit_source_boundary_preserves_identity_and_unknown_provider(self):
        legacy_account = self.store.create_account(self.h, 'Unresolved provider')
        plan = self.store.create_plan('water', 'Legacy unknown provider', rates={key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        legacy = create_preset_service(self.store, self.h, 'water', 'Legacy', '2026-01', legacy_account.account_id, plan.plan_id, bindings=(('supply', 'unused', 'main'), ('drainage', 'unused', 'main')))
        old = self.store.resolve_service(self.h, legacy.service_id, '2026-01')
        self.assertIsNone(old.measurement_bindings)
        for component in ('supply', 'drainage'):
            self.conn.execute("INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,'SUM','explicit')", (self.h, legacy.service_id, component, '2026-02', 'main'))
            for stream in ('cold', 'hot'):
                self.conn.execute('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)', (legacy.service_id, component, '2026-02', stream, 'main'))
        self.conn.commit()
        later = self.store.resolve_service(self.h, legacy.service_id, '2026-02')
        self.assertEqual(later.service.preset_key, 'water')
        assert later.plan is not None
        self.assertIsNone(later.plan.supplier_id)
        self.assertEqual(later.assignment.account_id, legacy_account.account_id)
        self.assertEqual([(b.component_key, b.stream_id) for b in later.bindings], [('drainage', 'cold'), ('drainage', 'hot'), ('supply', 'cold'), ('supply', 'hot')])
        self.assertEqual(self.store.resolve_service(self.h, legacy.service_id, '2026-01'), old)
        self.install()
        self.meters.commit(self.meters.prepare(self.h, 'unused', 'install'), self.values('100'))
        original = self.save('2026-01', {'cold': '105', 'hot': '103', 'unused': '107'})
        saved = self.save('2026-02', {'cold': '110', 'hot': '106'})
        self.assertEqual(self.periods.read(self.h, '2026-01'), original)
        charge = next(c for c in saved.charges if c.service_id == legacy.service_id)
        self.assertEqual(charge.calculated, Decimal('17'))
        payload = json.loads(charge.provenance)
        self.assertEqual(payload['configuration']['origin'], 'legacy')
        self.assertIsNone(payload['configuration']['provider_id'])
        self.assertEqual(payload['billing_mode'], 'metered')
        self.assertEqual(self.periods.read(self.h, '2026-02'), saved)
        self.assertEqual(self.periods.editor(self.h, '2026-02').services[-1].service.household_id, self.h)
        details = HouseholdPeriodReader(self.periods, self.h).get_utility_details('2026-02', legacy.service_id)
        assert details is not None
        self.assertEqual(details.calculated, Decimal('17'))

    def test_fixed_quantity_resolution_has_empty_dated_sources_and_assignment_boundary(self):
        component = TariffComponentDefinition('annual', 'Annual quantity', ChargeKind.QUANTITY, 'м³', rates=(TariffRateDefinition('2026-01-01', Decimal('2')),))
        create_offered_plan(self.store, TariffPlan('quantity-only', 'offer', 'Quantity', (component,)))
        self.map_plan('quantity-only', 'water-catalog')
        with self.assertRaises(HouseholdError):
            self.agreement('quantity-only', [])
        self.plan('fixed-only', [('fixed', '4', ())])
        self.install()
        # A complete synthetic future assignment removes all old metered components.
        self.conn.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id,provider_id,billing_method,revision) VALUES (?,?,?,?,?,?,'fixed',1)", (self.h, self.service.service_id, '2026-03', self.account.account_id, 'fixed-only', self.provider))
        self.conn.execute("INSERT INTO utility_assignment_metadata VALUES (?,?,?,?,?,?,'explicit')", (self.h, self.service.service_id, '2026-03', 'offer', self.account.account_id, 'fixed-only'))
        self.conn.commit()
        before = self.snapshot()
        result = self.store.resolve_service(self.h, self.service.service_id, '2026-03')
        assert result.plan is not None
        self.assertEqual((result.plan.plan_id, result.measurement_bindings, result.bindings), ('fixed-only', (), ()))
        self.assertEqual(self.periods.editor(self.h, '2026-03').streams, ())
        self.assertEqual(before, self.snapshot())
