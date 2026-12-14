"""Application contracts for shared catalogue reads and writes."""

from dataclasses import dataclass
from typing import Protocol

from core.metering_records import Supplier
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceTariffPlan,
    ServiceType,
    TariffPlan,
)


@dataclass(frozen=True)
class ProviderCutoffImpact:
    household_id: str
    household_name: str
    service_id: str
    service_title: str
    first_affected_month: str


@dataclass(frozen=True)
class ProviderCutoffPreparation:
    cutoff: ProviderCutoff
    affected: tuple[ProviderCutoffImpact, ...]
    authority: tuple[object, ...]


@dataclass(frozen=True)
class ProviderAvailabilityNotice:
    household_id: str
    service_id: str
    service_revision: int
    service_title: str
    provider_id: str
    provider_name: str
    cutoff_month: str
    switch_month: str | None
    cessation_month: str | None


@dataclass(frozen=True)
class CatalogServiceCommand:
    record: CatalogService
    # None means create; otherwise it is the retained revision to update.
    expected_revision: int | None = None


@dataclass(frozen=True)
class CatalogServicePreparation:
    command: CatalogServiceCommand
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class ProviderServiceCommand:
    record: ProviderService
    expected_revision: int | None = None


@dataclass(frozen=True)
class ProviderServicePreparation:
    command: ProviderServiceCommand
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class UtilityCatalogueCommand:
    operation: str
    record: ServiceType | ProviderOffering | TariffPlan


@dataclass(frozen=True)
class UtilityCataloguePreparation:
    command: UtilityCatalogueCommand
    configuration: tuple[tuple[object, ...], ...]


class CatalogueStorage(Protocol):
    def create_service_tariff_plan(self, record: ServiceTariffPlan) -> None: ...
    def list_service_tariff_plans(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ServiceTariffPlan, ...]: ...
    def list_catalog_services(self) -> tuple[CatalogService, ...]: ...
    def prepare_catalog_service(self, command: CatalogServiceCommand) -> CatalogServicePreparation: ...
    def commit_catalog_service(self, expected: CatalogServicePreparation) -> CatalogService: ...
    def save_catalog_service_with_providers(self, command: CatalogServiceCommand, existing_provider_ids: tuple[str, ...], new_provider_names: tuple[str, ...]) -> CatalogService: ...
    def list_provider_services(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ProviderService, ...]: ...
    def list_provider_cutoffs(self) -> tuple[ProviderCutoff, ...]: ...
    def prepare_provider_cutoff(self, cutoff: ProviderCutoff) -> ProviderCutoffPreparation: ...
    def commit_provider_cutoff(self, expected: ProviderCutoffPreparation) -> ProviderCutoff: ...
    def list_available_provider_services(self, catalog_service_id: str, month: str) -> tuple[ProviderService, ...]: ...
    def provider_availability_notices(self, household_id: str) -> tuple[ProviderAvailabilityNotice, ...]: ...
    def prepare_provider_service(self, command: ProviderServiceCommand) -> ProviderServicePreparation: ...
    def commit_provider_service(self, expected: ProviderServicePreparation) -> ProviderService: ...
    def list_utility_plans(self, offering_id: str | None = None) -> tuple[TariffPlan, ...]: ...
    def prepare_catalogue(self, command: UtilityCatalogueCommand) -> UtilityCataloguePreparation: ...
    def commit_catalogue(self, expected: UtilityCataloguePreparation) -> ServiceType | ProviderOffering | TariffPlan: ...
    def create_service_type(self, record: ServiceType) -> None: ...
    def list_service_types(self) -> tuple[ServiceType, ...]: ...
    def create_provider_offering(self, record: ProviderOffering) -> None: ...
    def list_provider_offerings(self) -> tuple[ProviderOffering, ...]: ...
    def create_utility_plan(self, record: TariffPlan) -> None: ...
    def list_suppliers(self) -> tuple[Supplier, ...]: ...
    def create_supplier(self, name: str) -> Supplier: ...
    def rename_supplier(self, supplier_id: str, expected_name: str, name: str) -> Supplier: ...
