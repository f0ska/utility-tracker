import unittest
from dataclasses import replace
from decimal import Decimal
from typing import Literal

from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.configuration_validation import UtilityConfigurationError
from core.households import (
    MeasurementBinding,
    MeterCapability,
    aggregate_measurement,
    assert_measurement_compatible,
)
from core.metering_records import Supplier
from core.service_catalogue import (
    Provider,
    ProviderOffering,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
    assert_offering_compatible,
)
from core.service_presets import built_in_service_type_key


class UtilityConfigurationTests(unittest.TestCase):
    def plan(self, roles=('main',)):
        return TariffPlan('plan', 'offer', 'Tariff', tuple(
            TariffComponentDefinition(key, key, ChargeKind.METERED, 'kWh', key)
            for key in roles), tuple(TariffMeasurementRole(key, key, 'kWh') for key in roles))

    def binding(self, key='main', sources=None, operation: Literal['single', 'SUM'] = 'single'):
        return MeasurementBinding('agreement', key, key, '2026-10',
                                  sources or (MeterCapability('meter', key, 'kWh'),), operation)

    def test_zones_belong_to_tariff_and_require_explicit_register_mapping(self):
        service_type = ServiceType('electricity', 'Electricity', 'energy')
        for roles in (('main',), ('night', 'day'), ('off_peak', 'shoulder', 'peak')):
            with self.subTest(roles=roles):
                plan = self.plan(roles)
                bindings = tuple(self.binding(key) for key in roles)
                meters = tuple(MeterCapability('meter', key, 'kWh') for key in roles)
                assert_measurement_compatible(plan, bindings, meters)
                self.assertEqual(service_type.measurement_kind, 'energy')
                with self.assertRaises(UtilityConfigurationError):
                    assert_measurement_compatible(plan, bindings, meters[:-1])
                with self.assertRaises(UtilityConfigurationError):
                    assert_measurement_compatible(plan, bindings[:-1], meters)

    def test_sum_requires_all_sources_and_can_reuse_readings(self):
        cold = MeterCapability('cold', 'main', 'm³')
        hot = MeterCapability('hot', 'main', 'm³')
        drainage = MeasurementBinding('a', 'drainage', 'volume', '2026-10', (cold, hot), 'SUM')
        supply = MeasurementBinding('a', 'supply', 'volume', '2026-10', (cold,))
        quantities = {('cold', 'main'): Decimal('2.25'), ('hot', 'main'): Decimal('1.50')}
        self.assertEqual(aggregate_measurement(drainage, quantities), Decimal('3.75'))
        self.assertEqual(aggregate_measurement(supply, quantities), Decimal('2.25'))
        self.assertIsNone(aggregate_measurement(drainage, {('cold', 'main'): Decimal(0)}))
        self.assertIsNone(aggregate_measurement(drainage, {**quantities, ('hot', 'main'): None}))
        self.assertEqual(aggregate_measurement(drainage, dict.fromkeys(quantities, Decimal(0))), Decimal(0))
        for sources, operation in (((cold, cold), 'SUM'), ((cold, hot), 'single'),
                                   ((cold, replace(hot, unit='kWh')), 'SUM'), ((), 'SUM')):
            with self.assertRaises(UtilityConfigurationError):
                replace(drainage, sources=sources, operation=operation)
        for bad in ('-1', 'NaN', 'Infinity'):
            with self.assertRaises(UtilityConfigurationError):
                aggregate_measurement(supply, {('cold', 'main'): Decimal(bad)})

    def test_component_structure_and_complete_bindings(self):
        plan = self.plan()
        binding = self.binding()
        capability = MeterCapability('meter', 'main', 'kWh')
        for bindings in ((), (binding, binding), (replace(binding, role_key='other'),),
                         (replace(binding, sources=(replace(capability, unit='m³'),)),)):
            with self.assertRaises(UtilityConfigurationError):
                assert_measurement_compatible(plan, bindings, (capability,))
        for invalid in (replace(plan.components[0], channel_key='unknown'),
                        replace(plan.components[0], unit='m³')):
            with self.assertRaises(UtilityConfigurationError):
                replace(plan, components=(invalid,))
        with self.assertRaises(UtilityConfigurationError):
            replace(plan, measurement_roles=plan.measurement_roles * 2)
        with self.assertRaises(UtilityConfigurationError):
            replace(plan, components=plan.components * 2)

    def test_provider_identity_and_tariff_selection(self):
        self.assertIs(Provider, Supplier)
        provider = Provider('provider', 'Same name')
        service_type = ServiceType('type', 'Electricity', 'energy')
        offering = ProviderOffering('offer', 'provider', 'type')
        plan = self.plan()
        assert_offering_compatible(service_type, provider, offering, plan)
        for changed in (replace(offering, provider_id='other'),
                        replace(offering, service_type_id='other'),
                        replace(offering, active=False)):
            with self.assertRaises(UtilityConfigurationError):
                assert_offering_compatible(service_type, provider, changed, plan)
        with self.assertRaises(UtilityConfigurationError):
            assert_offering_compatible(service_type, replace(provider, archived=True), offering, plan)
        with self.assertRaises(UtilityConfigurationError):
            assert_offering_compatible(service_type, provider, offering, replace(plan, offering_id='other'))

    def test_fixed_quantity_and_dated_decimal_rates_are_preserved(self):
        rates = (TariffRateDefinition('2026-01-01', None), TariffRateDefinition('2026-02-01', Decimal(0)))
        plan = TariffPlan('p', 'o', 'Distribution', (
            TariffComponentDefinition('volume', 'Annual volume', ChargeKind.QUANTITY, 'm³', rates=rates),
            TariffComponentDefinition('fee', 'Fixed fee', ChargeKind.FIXED, rates=rates)))
        assert_measurement_compatible(plan, (), ())
        self.assertIsNone(plan.components[0].rates[0].value)
        self.assertEqual(plan.components[0].rates[1].value, Decimal(0))

    def test_legacy_mapping_is_explicit_and_versioned(self):
        self.assertEqual(built_in_service_type_key('gas', 1), 'gas')
        self.assertEqual(built_in_service_type_key('gas_dist', 1), 'gas')
        self.assertEqual(built_in_service_type_key('water', 1), 'cold_water')
        self.assertIsNone(built_in_service_type_key('unknown', 1))
        self.assertIsNone(built_in_service_type_key('water', 2))
