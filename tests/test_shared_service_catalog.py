"""Pure contracts for shared service selection and billing."""
import unittest
from decimal import Decimal

from application.household_storage import ServiceChange, ServiceSetup
from core.catalog import ChargeKind, TariffComponentDefinition
from core.households import (
    BillingMethod,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    assert_measurement_compatible,
    assert_service_method_compatible,
)
from core.metering_records import Supplier
from core.period_workflow import (
    AmountUpdate,
    UtilityPeriodInput,
    validate_monthly_amount,
)
from core.service_catalogue import (
    CatalogService,
    ProviderService,
    ServiceTariffPlan,
    TariffMeasurementRole,
    assert_provider_service_available,
)


class SharedServiceContractTest(unittest.TestCase):
    def setUp(self):
        self.component = TariffComponentDefinition('usage', 'Usage', ChargeKind.METERED, 'kWh', 'power')
        self.plan = ServiceTariffPlan('one-zone', 'provider', 'electricity', 'One zone', (self.component,),
                                      (TariffMeasurementRole('power', 'Power', 'kWh'),))

    def test_shared_service_and_plan_with_independent_subscriptions(self):
        first = HouseholdService('a', 'apartment-a', None, None, 'Electricity', catalog_service_id='electricity')
        second = HouseholdService('b', 'apartment-b', None, None, 'Electricity', catalog_service_id='electricity')
        self.assertNotEqual(first.service_id, second.service_id)
        self.assertEqual(first.catalog_service_id, second.catalog_service_id)
        assert_provider_service_available(CatalogService('electricity', 'Electricity'),
                                          ProviderService('provider', 'electricity'), Supplier('provider', 'Utility'))
        assert_service_method_compatible('metered', self.plan, 'provider', first.catalog_service_id or '')
        assert_service_method_compatible('metered', self.plan, 'provider', second.catalog_service_id or '')

    def test_wrong_service_or_provider_rejected_even_for_same_unit(self):
        for provider, service in (('provider', 'other'), ('other', 'electricity')):
            with self.subTest(provider=provider, service=service), self.assertRaises(ValueError):
                assert_service_method_compatible('metered', self.plan, provider, service)
        with self.assertRaises(ValueError):
            assert_provider_service_available(CatalogService('other', 'Other'),
                                              ProviderService('provider', 'electricity'), Supplier('provider', 'Utility'))
        with self.assertRaises(ValueError):
            assert_provider_service_available(CatalogService('electricity', 'Electricity', archived=True),
                                              ProviderService('provider', 'electricity'), Supplier('provider', 'Utility'))

    def test_methods_and_explicit_sources(self):
        fixed = ServiceTariffPlan('fixed', 'provider', 'electricity', 'Fixed',
                                  (TariffComponentDefinition('f', 'Fixed', ChargeKind.FIXED),))
        assert_service_method_compatible('fixed', fixed, 'provider', 'electricity')
        assert_service_method_compatible('monthly_amount', None, 'provider', 'electricity')
        cases: tuple[tuple[BillingMethod, ServiceTariffPlan], ...] = (('fixed', self.plan), ('metered', fixed), ('monthly_amount', fixed), ('legacy_quantity', fixed))
        for method, plan in cases:
            with self.subTest(method=method), self.assertRaises(ValueError):
                assert_service_method_compatible(method, plan, 'provider', 'electricity')
        source = MeterCapability('meter', 'register', 'kWh')
        binding = MeasurementBinding('a', 'usage', 'power', '2026-01', (source,))
        assert_measurement_compatible(self.plan, (binding,), (source,))
        with self.assertRaises(ValueError):
            assert_measurement_compatible(self.plan, (binding,), ())
        with self.assertRaises(ValueError):
            ServiceTariffPlan('q', 'provider', 'electricity', 'Quantity',
                              (TariffComponentDefinition('q', 'Quantity', ChargeKind.QUANTITY, 'm2'),))

    def test_change_explicit_legacy_catalogue_repair(self):
        change = ServiceChange('h', 's', 'p', 'a', 'monthly_amount', '2026-01',
                               catalog_service_id='electricity')
        self.assertEqual(change.catalog_service_id, 'electricity')
        self.assertIsNone(ServiceChange('h', 's', 'p', 'a', 'monthly_amount', '2026-01').catalog_service_id)
        with self.assertRaises(ValueError):
            ServiceChange('h', 's', 'p', 'a', 'monthly_amount', '2026-01', catalog_service_id=' ')

    def test_monthly_amount_and_quantity_commands(self):
        setup = ServiceSetup('household', 'provider', 'account', 'monthly_amount', '2026-01', 'electricity')
        self.assertIsNone(setup.title)
        self.assertEqual(validate_monthly_amount(UtilityPeriodInput('a', billed=AmountUpdate(Decimal('0')))), 0)
        for amount in (None, Decimal('NaN'), Decimal('Infinity'), Decimal('-1')):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                validate_monthly_amount(UtilityPeriodInput('a', billed=AmountUpdate(amount)))
        with self.assertRaises(ValueError):
            validate_monthly_amount(UtilityPeriodInput('a'))
        with self.assertRaises(ValueError):
            ServiceChange('h', 's', 'p', 'a', 'legacy_quantity', '2026-01', 'plan')


if __name__ == '__main__':
    unittest.main()
