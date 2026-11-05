"""Independent synthetic month assertions through the household boundary."""
import json
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import db_households
import db_metering
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds, charge_write_scope
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from application.household_storage import HouseholdStreamInput
from core.catalog import TariffRateDefinition
from core.households import HouseholdConflictError, HouseholdError
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
from core.period_workflow import AmountUpdate, UtilityPeriodInput
from db_migrations import _create_schema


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
        self.store = SQLiteHouseholds(connection)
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
            self.meters.create_stream(MeasurementStream(stream, household, (MeasurementChannel('main', 'main', 'м³'),)))
            self.services[household] = self.add_service(household, stream)

    def add_service(self, household, stream, title='Water'):
        return self.store.create_service(household, 'water', title, '2026-01', self.accounts[household].account_id, self.plan.plan_id, bindings=(('supply', stream, 'main'), ('drainage', stream, 'main')))

    @staticmethod
    def values(value):
        return (ChannelValue('main', Decimal(value)),)

    def install(self, household, stream, value='100'):
        prepared = self.meters.prepare(household, stream, 'install')
        return self.meters.commit(prepared, self.values(value))

    def save(self, household, month, value=None):
        editor = self.periods.editor(household, month)
        readings = ()
        if value is not None:
            readings = tuple(HouseholdStreamInput(s.stream.stream_id, next(e.episode_id for e in s.episodes if e.closing is None), self.values(value)) for s in editor.streams)
        return self.periods.save(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), readings)

    def change_saved_role_configuration(self, household, service, account, plan):
        from adapters.household_tariffs import HouseholdTariffs
        from application.desktop_household_contract import SharedRateEdit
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
            self.meters.create_stream(MeasurementStream(stream, household, channels))
        service = self.store.create_service(household, 'electricity', 'Role electricity', '2026-01', account.account_id, plan.plan_id, submission_supplier_account_id=external.supplier_account_id, bindings=(('night', 'report-z-night', 'main'), ('day', 'report-a-day', 'main')))
        for stream, opening in (('report-a-day', '230'), ('report-z-night', '90')):
            self.meters.commit(self.meters.prepare(household, stream, 'install'), (ChannelValue('main', Decimal(opening)), ChannelValue('spare', Decimal('990'))))
        editor = self.periods.editor(household, '2026-01')
        inputs = tuple(HouseholdStreamInput(item.stream.stream_id, item.episodes[0].episode_id, (ChannelValue('main', Decimal('250' if item.stream.stream_id == 'report-a-day' else '100')), ChannelValue('spare', Decimal('999')))) for item in editor.streams)
        self.periods.save(editor, (UtilityPeriodInput(service.service_id),), inputs)
        return household, service, account, plan


class HouseholdPeriodTests(HouseholdFixture):
    def test_fixed_garbage_saved_without_readings(self):
        from adapters.household_periods import HouseholdPeriodReader
        from core.period_workflow import CalculationDetailsStatus
        from core.services import BillingMode

        household = self.store.create_household('Waste').household_id
        account = self.store.create_account(household, 'Waste account')
        plan = self.store.create_plan('garbage', 'Waste rate', rates={'monthly': (TariffRateDefinition('2026-01-01', Decimal('47.06')),)})
        service = self.store.create_service(household, 'garbage', 'Waste', '2026-02', account.account_id, plan.plan_id)
        editor = self.periods.editor(household, '2026-02')
        self.assertEqual((), editor.streams)
        charge = self.periods.save(editor, (UtilityPeriodInput(service.service_id),)).charges[0]
        self.assertEqual(Decimal('47.06'), charge.calculated)
        self.assertEqual(Decimal('47.06'), sum(line.amount for line in charge.lines))
        details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-02').utilities[0]
        self.assertEqual(BillingMode.FIXED, details.billing_mode)
        self.assertEqual(CalculationDetailsStatus.SNAPSHOT, details.calculation_details)
        self.assertEqual(Decimal('47.06'), details.calculated)
        self.assertEqual('Фіксований тариф', HouseholdPeriodReader(self.periods, household).get_utilities('2026-02')[0].description)
        replacement = self.store.create_account(household, 'Future')
        self.store.assign_service(household, service.service_id, '2026-03', replacement.account_id, plan.plan_id, expected_revision=service.revision)
        self.assertEqual('Фіксований тариф', HouseholdPeriodReader(self.periods, household).get_utilities('2026-02')[0].description)

    def test_explicit_fixed_description_uses_frozen_plan(self):
        from adapters.household_periods import HouseholdPeriodReader
        from application.household_storage import UtilityAgreementSetup
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.utility_configuration import ProviderOffering, ServiceType, TariffPlan

        household = self.store.create_household('Fixed').household_id
        supplier = self.store.create_supplier('Fixed supplier')
        external = self.store.create_supplier_account(household, supplier.supplier_id, 'fixed')
        account = self.store.create_account(household, 'Account', external.supplier_account_id)
        self.store.create_service_type(ServiceType('fixed-type', 'Fixed', 'none'))
        self.store.create_provider_offering(ProviderOffering('fixed-offer', supplier.supplier_id, 'fixed-type'))
        self.store.create_utility_plan(TariffPlan('fixed-plan', 'fixed-offer', 'Fixed',
            (TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=(TariffRateDefinition('2026-01-01', Decimal('5')),)),), ()))
        service = self.store.configure_utility(UtilityAgreementSetup(household, 'fixed-type', 'fixed-offer',
            'fixed-plan', account.account_id, '2026-01', 'Fixed', ()))
        charge = self.periods.save(self.periods.editor(household, '2026-01'), (UtilityPeriodInput(service.service_id),)).charges[0]
        self.assertEqual(Decimal('5'), charge.calculated)
        reader = HouseholdPeriodReader(self.periods, household)
        self.assertEqual('Фіксований тариф', reader.get_utilities('2026-01')[0].description)

    def test_mixed_fixed_quantity_plan_is_not_fixed_description(self):
        from adapters.household_periods import HouseholdPeriodReader
        from application.household_storage import UtilityAgreementSetup
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.period_workflow import NamedValue
        from core.utility_configuration import ProviderOffering, ServiceType, TariffPlan

        household = self.store.create_household('Mixed').household_id
        supplier = self.store.create_supplier('Mixed supplier')
        external = self.store.create_supplier_account(household, supplier.supplier_id, 'mixed')
        account = self.store.create_account(household, 'Account', external.supplier_account_id)
        self.store.create_service_type(ServiceType('mixed-type', 'Mixed', 'none'))
        self.store.create_provider_offering(ProviderOffering('mixed-offer', supplier.supplier_id, 'mixed-type'))
        rate = (TariffRateDefinition('2026-01-01', Decimal('5')),)
        self.store.create_utility_plan(TariffPlan('mixed-plan', 'mixed-offer', 'Mixed', (
            TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=rate),
            TariffComponentDefinition('quantity', 'Quantity', ChargeKind.QUANTITY, unit='м³', rates=rate),), ()))
        service = self.store.configure_utility(UtilityAgreementSetup(household, 'mixed-type', 'mixed-offer',
            'mixed-plan', account.account_id, '2026-01', 'Mixed', ()))
        charge = self.periods.save(self.periods.editor(household, '2026-01'),
            (UtilityPeriodInput(service.service_id, quantities=(NamedValue('quantity', Decimal('2')),)),)).charges[0]
        self.assertEqual(Decimal('15'), charge.calculated)
        self.assertEqual('Обсяг: 2 м³', HouseholdPeriodReader(self.periods, household).get_utilities('2026-01')[0].description)

    def test_mixed_metered_plan_is_not_fixed_description(self):
        from adapters.household_periods import HouseholdPeriodReader
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        self.assertEqual('Показник: 110', HouseholdPeriodReader(self.periods, self.a).get_utilities('2026-01')[0].description)

    def test_saved_roles_select_exact_bound_sources_in_preset_order(self):
        from dataclasses import replace

        from adapters.household_periods import HouseholdPeriodReader
        household, _, _, _ = self.saved_role_fixture()
        charge = self.periods.read(household, '2026-01').charges[0]
        self.assertEqual('Показники: Ніч 100 | День 250', HouseholdPeriodReader(self.periods, household).get_utilities('2026-01')[0].description)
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
            self.assertEqual('Показники: День 250.125', reader.get_utilities('2026-01')[0].description)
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
            self.assertEqual('Показники: Night role 100 kWh | Day role 250 kWh', reader.get_utilities('2026-01')[0].description)

    def test_explicit_roles_and_quantity_descriptions_use_saved_values(self):
        from adapters.household_periods import HouseholdPeriodReader
        from application.household_storage import UtilityAgreementSetup
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.period_workflow import NamedValue
        from core.utility_configuration import (MeasurementBinding, MeterCapability, ProviderOffering,
            ServiceType, TariffMeasurementRole, TariffPlan)

        self.install(self.a, 'a', '0')
        provider = self.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?',
            (self.accounts[self.a].supplier_account_id,)).fetchone()[0]
        self.store.create_service_type(ServiceType('explicit-type', 'Explicit', 'volume'))
        self.store.create_provider_offering(ProviderOffering('explicit-offer', provider, 'explicit-type'))
        rate = (TariffRateDefinition('2026-01-01', Decimal('2')),)
        components = (TariffComponentDefinition('usage', 'Usage', ChargeKind.METERED, 'м³', 'main', rate),
                      TariffComponentDefinition('extra', 'Extra', ChargeKind.QUANTITY, 'м³', None, rate))
        self.store.create_utility_plan(TariffPlan('explicit-plan', 'explicit-offer', 'Explicit', components,
            (TariffMeasurementRole('main', 'Saved role', 'м³'),)))
        binding = MeasurementBinding('prepared', 'usage', 'main', '2026-01', (MeterCapability('a', 'main', 'м³'),), 'single')
        service = self.store.configure_utility(UtilityAgreementSetup(self.a, 'explicit-type', 'explicit-offer', 'explicit-plan',
            self.accounts[self.a].account_id, '2026-01', 'Explicit', (binding,)))
        editor = self.periods.editor(self.a, '2026-01')
        inputs = tuple(UtilityPeriodInput(item.service.service_id, quantities=(NamedValue('extra', Decimal('0.125')),))
                       if item.service.service_id == service.service_id else UtilityPeriodInput(item.service.service_id)
                       for item in editor.services)
        readings = tuple(HouseholdStreamInput(stream.stream.stream_id, stream.episodes[0].episode_id,
                         (ChannelValue('main', Decimal('0')),)) for stream in editor.streams)
        saved = self.periods.save(editor, inputs, readings)
        reader = HouseholdPeriodReader(self.periods, self.a)
        expected = 'Показник: 0 м³ | Extra 0.125 м³'
        for _ in range(2):
            self.assertEqual(expected, next(u.description for u in reader.get_utilities('2026-01') if u.key == service.service_id))
        self.assertEqual(saved, self.periods.read(self.a, '2026-01'))

    def test_explicit_multiple_quantities_preserve_order_and_zero(self):
        from adapters.household_periods import HouseholdPeriodReader
        from application.household_storage import UtilityAgreementSetup
        from core.catalog import ChargeKind, TariffComponentDefinition
        from core.period_workflow import NamedValue
        from core.utility_configuration import ProviderOffering, ServiceType, TariffPlan

        household = self.store.create_household('Quantities').household_id
        supplier = self.store.create_supplier('Quantity supplier')
        external = self.store.create_supplier_account(household, supplier.supplier_id, 'quantity')
        account = self.store.create_account(household, 'Account', external.supplier_account_id)
        self.store.create_service_type(ServiceType('quantity-type', 'Quantity', 'none'))
        self.store.create_provider_offering(ProviderOffering('quantity-offer', supplier.supplier_id, 'quantity-type'))
        rate = (TariffRateDefinition('2026-01-01', Decimal('5')),)
        components = (TariffComponentDefinition('z', 'First', ChargeKind.QUANTITY, 'м³', rates=rate),
                      TariffComponentDefinition('a', 'Second', ChargeKind.QUANTITY, 'шт', rates=rate))
        self.store.create_utility_plan(TariffPlan('quantity-plan', 'quantity-offer', 'Quantity', components, ()))
        service = self.store.configure_utility(UtilityAgreementSetup(household, 'quantity-type', 'quantity-offer',
            'quantity-plan', account.account_id, '2026-01', 'Quantity', ()))
        saved = self.periods.save(self.periods.editor(household, '2026-01'),
            (UtilityPeriodInput(service.service_id, quantities=(NamedValue('z', Decimal('0')), NamedValue('a', Decimal('1.250')))),))
        reader = HouseholdPeriodReader(self.periods, household)
        self.assertEqual('Обсяг: Second 1.250 шт | First 0 м³', reader.get_utilities('2026-01')[0].description)
        self.assertEqual(saved, self.periods.read(household, '2026-01'))

    def test_water_gas_shared_main_filters_extra_channels_and_deduplicates(self):
        from adapters.household_periods import HouseholdPeriodReader
        household = self.store.create_household('Shared main').household_id
        account = self.store.create_account(household, 'Shared account')
        self.meters.create_stream(MeasurementStream('shared-main', household, (MeasurementChannel('main', 'main', 'м³'), MeasurementChannel('gas', 'main', 'м³'), MeasurementChannel('spare', 'main', 'м³'))))
        gas = self.store.create_plan('gas', 'Gas', rates={'usage': (TariffRateDefinition('2026-01-01', Decimal('1')),)})
        water = self.store.create_plan('water', 'Water', rates={key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('supply', 'drainage', 'subscription')})
        for key, plan, bindings in (('gas', gas, (('usage', 'shared-main', 'gas'),)), ('water', water, (('supply', 'shared-main', 'main'), ('drainage', 'shared-main', 'main')))):
            self.store.create_service(household, key, key, '2026-01', account.account_id, plan.plan_id, bindings=bindings)
        self.meters.commit(self.meters.prepare(household, 'shared-main', 'install'), (ChannelValue('main', Decimal('90')), ChannelValue('gas', Decimal('60')), ChannelValue('spare', Decimal('990'))))
        editor = self.periods.editor(household, '2026-01')
        self.periods.save(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), (HouseholdStreamInput('shared-main', editor.streams[0].episodes[0].episode_id, (ChannelValue('main', Decimal('100')), ChannelValue('gas', Decimal('70')), ChannelValue('spare', Decimal('999')))),))
        reader = HouseholdPeriodReader(self.periods, household)
        self.assertEqual({'Показник: 70', 'Показник: 100'}, {u.description for u in reader.get_utilities('2026-01')})
        details = reader.get_period_details('2026-01')
        assert details is not None
        self.assertEqual(2, len(details.utilities))
        for utility in details.utilities:
            self.assertEqual(('main',), utility.active_channel_keys)
            self.assertEqual((Decimal('70' if utility.preset_key == 'gas' else '100'),), tuple(r.value for r in utility.readings))

    def test_electricity_one_stream_duplicate_instances_keep_semantic_roles(self):
        from adapters.household_periods import HouseholdPeriodReader
        household = self.store.create_household('One stream').household_id
        account = self.store.create_account(household, 'One stream account')
        plan = self.store.create_plan('electricity', 'One stream rates', rates={key: (TariffRateDefinition('2026-01-01', Decimal(rate)),) for key, rate in (('night', '1'), ('day', '2'))})
        self.meters.create_stream(MeasurementStream('one-stream', household, (MeasurementChannel('a', 'day', 'кВт·год'), MeasurementChannel('z', 'night', 'кВт·год'), MeasurementChannel('spare', 'day', 'кВт·год'))))
        for title in ('Electricity one', 'Electricity two'):
            self.store.create_service(household, 'electricity', title, '2026-01', account.account_id, plan.plan_id, bindings=(('night', 'one-stream', 'z'), ('day', 'one-stream', 'a')))
        self.meters.commit(self.meters.prepare(household, 'one-stream', 'install'), (ChannelValue('z', Decimal('90')), ChannelValue('a', Decimal('230')), ChannelValue('spare', Decimal('990'))))
        editor = self.periods.editor(household, '2026-01')
        self.periods.save(editor, tuple(UtilityPeriodInput(item.service.service_id) for item in editor.services), (HouseholdStreamInput('one-stream', editor.streams[0].episodes[0].episode_id, (ChannelValue('z', Decimal('100')), ChannelValue('a', Decimal('250')), ChannelValue('spare', Decimal('999')))),))
        details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-01')
        assert details is not None
        self.assertEqual({'Показники: Ніч 100 | День 250'}, {u.description for u in HouseholdPeriodReader(self.periods, household).get_utilities('2026-01')})
        self.assertEqual({'Electricity one', 'Electricity two'}, {item.title for item in details.utilities})
        for item in details.utilities:
            self.assertEqual(('night', 'day'), item.active_channel_keys)
            self.assertEqual((Decimal('100'), Decimal('250')), tuple(r.value for r in item.readings))
            self.assertEqual(Decimal('50'), item.calculated)

    def test_quantity_projection_defaults_saved_authority_and_stale_editor(self):
        from core.period_workflow import NamedValue

        plan = self.store.create_plan('gas_dist', 'Distribution', rates={'distribution': (TariffRateDefinition('2026-01-01', Decimal('1')),)})
        instances = [self.store.create_service(h, 'gas_dist', title, '2026-02', self.accounts[h].account_id, plan.plan_id) for h, title in ((self.a, 'One'), (self.a, 'Two'), (self.a, 'Missing'), (self.b, 'Other'))]
        for service, value in zip((instances[0], instances[1], instances[3]), ('7', '9', '11'), strict=True):
            self.store.save_quantity_defaults(service.household_id, service.service_id, service.revision, (NamedValue('distribution', Decimal(value)),))
        retained = self.periods.editor(self.a, '2026-02')
        projected = {v.service_id: v.values for v in retained.quantity_values}
        self.assertEqual((NamedValue('distribution', Decimal('7')),), projected[instances[0].service_id])
        self.assertEqual((NamedValue('distribution', Decimal('9')),), projected[instances[1].service_id])
        self.assertEqual((), projected[instances[2].service_id])
        other = self.periods.editor(self.b, '2026-02')
        self.assertEqual((NamedValue('distribution', Decimal('11')),), next(v.values for v in other.quantity_values if v.service_id == instances[3].service_id))
        revision, _ = self.store.quantity_defaults(self.a, instances[0].service_id)
        self.store.save_quantity_defaults(self.a, instances[0].service_id, revision, (NamedValue('distribution', Decimal('8')),))
        with self.assertRaises(HouseholdConflictError):
            self.periods.save(retained, ())
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_periods').fetchone()[0])
        fresh = self.periods.editor(self.a, '2026-02')
        self.assertEqual((NamedValue('distribution', Decimal('8')),), next(v.values for v in fresh.quantity_values if v.service_id == instances[0].service_id))
        inputs = tuple(UtilityPeriodInput(s.service.service_id, quantities=(NamedValue('distribution', Decimal('13')),)) if s.service.preset_key == 'gas_dist' else UtilityPeriodInput(s.service.service_id) for s in fresh.services)
        self.periods.save(fresh, inputs)
        revision, _ = self.store.quantity_defaults(self.a, instances[0].service_id)
        self.store.save_quantity_defaults(self.a, instances[0].service_id, revision, (NamedValue('distribution', Decimal('99')),))
        from adapters.household_periods import HouseholdPeriodReader
        self.assertEqual({'Обсяг: 13 м³'}, {u.description for u in HouseholdPeriodReader(self.periods, self.a).get_utilities('2026-02') if u.key in {i.service_id for i in instances}})
        saved = self.periods.editor(self.a, '2026-02')
        self.assertEqual((NamedValue('distribution', Decimal('13')),), next(v.values for v in saved.quantity_values if v.service_id == instances[0].service_id))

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

    def test_late_endpoint_closure_failure_rolls_back_saved_charge(self):
        self.install(self.a, 'a')
        self.store.disconnect_service(self.a, self.services[self.a].service_id, '2026-01', expected_revision=0)
        self.conn.execute("CREATE TEMP TRIGGER fail_close BEFORE UPDATE OF closing_month ON metering_episodes BEGIN SELECT RAISE(ABORT,'endpoint failure'); END")
        with self.assertRaisesRegex(HouseholdError, 'endpoint failure'):
            self.save(self.a, '2026-01', '110')
        self.assertEqual(self.periods.list_periods(self.a), ())
        self.assertEqual(self.conn.execute('SELECT count(*) FROM household_write_scope').fetchone()[0], 0)
        self.conn.execute('DROP TRIGGER fail_close')
        self.assertEqual(self.save(self.a, '2026-01', '110').charges[0].calculated, Decimal('123'))

    def test_stale_editor_foreign_inputs_duplicate_endpoints_reject(self):
        self.install(self.a, 'a')
        editor = self.periods.editor(self.a, '2026-01')
        self.add_service(self.a, 'a', 'New')
        with self.assertRaises(HouseholdConflictError):
            self.periods.save(editor, (UtilityPeriodInput(self.services[self.a].service_id),))
        editor = self.periods.editor(self.a, '2026-01')
        with self.assertRaises(HouseholdError):
            self.periods.save(editor, (UtilityPeriodInput(self.services[self.b].service_id),))
        with self.assertRaises(HouseholdError):
            self.periods.save(editor, tuple(UtilityPeriodInput(s.service.service_id) for s in editor.services), (HouseholdStreamInput('b', 'foreign', self.values('101')),))
        self.assertEqual(self.periods.list_periods(self.a), ())

    def test_saved_snapshot_and_stale_selection_guard(self):
        self.install(self.a, 'a')
        workflow = DesktopHouseholdWorkflow(self.store, self.periods)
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

    def test_missing_previous_endpoint_never_uses_latest_earlier(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        with self.assertRaisesRegex(HouseholdError, 'immediately preceding'):
            self.save(self.a, '2026-03', '130')
        self.assertEqual(self.periods.list_periods(self.a), ('2026-01',))

    def test_missing_meter_supports_provider_snapshot_without_invented_quantity(self):
        editor = self.periods.editor(self.a, '2026-01')
        result = self.periods.save(editor, (UtilityPeriodInput(self.services[self.a].service_id, billed=AmountUpdate(Decimal('42'))),))
        charge = result.charges[0]
        self.assertIsNone(charge.calculated)
        self.assertEqual(charge.billed, Decimal('42'))
        self.assertEqual(charge.lines, ())

    def test_native_saved_empty_period_remains_saved(self):
        empty = self.store.create_household('Empty').household_id
        saved = self.periods.save(self.periods.editor(empty, '2026-01'), ())
        self.assertEqual(0, saved.revision)
        self.assertEqual(0, self.periods.editor(empty, '2026-01').period_revision)
        with self.assertRaisesRegex(HouseholdError, 'already saved'):
            self.periods.save(self.periods.editor(empty, '2026-01'), ())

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
