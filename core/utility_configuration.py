"""Compatibility imports for the former combined configuration module."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Mapping

from core.catalog import ChargeKind, TariffComponentDefinition
from core.configuration_validation import (
    UtilityConfigurationError,
)
from core.households import (
    BillingMethod,
    HouseholdError,
    HouseholdPlan,
    MeasurementBinding,
    MeterCapability,
    aggregate_measurement,
    assert_measurement_compatible,
    assert_service_method_compatible,
    validate_month,
)
from core.metering_records import Supplier
from core.service_catalogue import (
    CatalogService,
    MeasurementKind,
    Provider,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceTariffPlan,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
    assert_offering_compatible,
    assert_provider_service_available,
    effective_provider_cutoff,
)

__all__ = [
    'BillingMethod',
    'CatalogService',
    'ChargeKind',
    'Decimal',
    'HouseholdError',
    'HouseholdPlan',
    'Literal',
    'Mapping',
    'MeasurementBinding',
    'MeasurementKind',
    'MeterCapability',
    'Provider',
    'ProviderCutoff',
    'ProviderOffering',
    'ProviderService',
    'ServiceTariffPlan',
    'ServiceType',
    'Supplier',
    'TariffComponentDefinition',
    'TariffMeasurementRole',
    'TariffPlan',
    'UtilityConfigurationError',
    'aggregate_measurement',
    'assert_measurement_compatible',
    'assert_offering_compatible',
    'assert_provider_service_available',
    'assert_service_method_compatible',
    'dataclass',
    'effective_provider_cutoff',
    'validate_month',
]
