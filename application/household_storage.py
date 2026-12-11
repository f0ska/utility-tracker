"""Household configuration capability, independent of persistence/toolkits."""
# Month and meter values are retained independently of toolkit form widgets.
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from core.catalog import TariffRateDefinition, UtilityDefinition
from core.households import (
    BillingMethod,
    HouseholdAccount,
    HouseholdComponentBinding,
    HouseholdContext,
    HouseholdPlan,
    HouseholdService,
    PendingFinalReading,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
)
from core.metering import ChannelValue, MeasurementStream
from core.metering_records import (
    Household,
    HouseholdManagementRow,
    StreamSnapshot,
    Supplier,
    SupplierAccount,
)
from core.period_workflow import (
    ChargeLineSnapshot,
    NamedValue,
    UtilityBillDetails,
    UtilityPeriodInput,
)
from core.utility_configuration import (
    CatalogService,
    MeasurementBinding,
    MeterCapability,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceTariffPlan,
    ServiceType,
    TariffPlan,
)


@dataclass(frozen=True)
class HouseholdMeterServiceConfiguration:
    service: HouseholdService
    origin: Literal['legacy', 'explicit']
    service_type: ServiceType | None
    has_explicit_measurement: bool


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


class HouseholdStorage(Protocol):
    def create_service_tariff_plan(self, record: ServiceTariffPlan) -> None: ...
    def list_service_tariff_plans(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ServiceTariffPlan, ...]: ...
    def list_catalog_services(self) -> tuple[CatalogService, ...]: ...
    def prepare_catalog_service(self, command: 'CatalogServiceCommand') -> 'CatalogServicePreparation': ...
    def commit_catalog_service(self, expected: 'CatalogServicePreparation') -> CatalogService: ...
    def save_catalog_service_with_providers(self, command: 'CatalogServiceCommand', existing_provider_ids: tuple[str, ...], new_provider_names: tuple[str, ...]) -> CatalogService: ...
    def list_provider_services(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ProviderService, ...]: ...
    def list_provider_cutoffs(self) -> tuple[ProviderCutoff, ...]: ...
    def prepare_provider_cutoff(self, cutoff: ProviderCutoff) -> ProviderCutoffPreparation: ...
    def commit_provider_cutoff(self, expected: ProviderCutoffPreparation) -> ProviderCutoff: ...
    def list_available_provider_services(self, catalog_service_id: str, month: str) -> tuple[ProviderService, ...]: ...
    def provider_availability_notices(self, household_id: str) -> tuple[ProviderAvailabilityNotice, ...]: ...
    def prepare_provider_service(self, command: 'ProviderServiceCommand') -> 'ProviderServicePreparation': ...
    def commit_provider_service(self, expected: 'ProviderServicePreparation') -> ProviderService: ...
    def prepare_service(self, command: 'ServiceSetup | ServiceChange') -> 'ServiceConfigurationPreparation': ...
    def commit_service(self, expected: 'ServiceConfigurationPreparation') -> HouseholdService: ...
    def list_metering_service_configurations(self, household_id: str) -> tuple[HouseholdMeterServiceConfiguration, ...]: ...
    def list_utility_plans(self, offering_id: str | None = None) -> tuple[TariffPlan, ...]: ...
    def prepare_utility(self, command: 'UtilityAgreementSetup | UtilityAgreementChange') -> 'UtilityConfigurationPreparation': ...
    def commit_utility(self, expected: 'UtilityConfigurationPreparation') -> HouseholdService: ...
    def prepare_catalogue(self, command: 'UtilityCatalogueCommand') -> 'UtilityCataloguePreparation': ...
    def commit_catalogue(self, expected: 'UtilityCataloguePreparation') -> ServiceType | ProviderOffering | TariffPlan: ...
    def create_service_type(self, record: ServiceType) -> None: ...
    def list_service_types(self) -> tuple[ServiceType, ...]: ...
    def create_provider_offering(self, record: ProviderOffering) -> None: ...
    def list_provider_offerings(self) -> tuple[ProviderOffering, ...]: ...
    def create_utility_plan(self, record: TariffPlan) -> None: ...
    def configure_utility(self, setup: 'UtilityAgreementSetup') -> HouseholdService: ...
    def workspace_context(self) -> HouseholdContext: ...
    def save_workspace(self, context: HouseholdContext) -> None: ...
    def list_household_management(self) -> tuple[HouseholdManagementRow, ...]: ...
    def archive_household(self, household_id: str) -> None: ...
    def validate_archive_final_reading(self, pending: PendingFinalReading) -> None: ...
    def restore_household(self, household_id: str) -> None: ...
    def delete_household(self, household_id: str) -> None: ...
    def list_households(self) -> tuple[Household, ...]: ...
    def create_household(self, name: str, address: str | None = None) -> Household: ...
    def list_suppliers(self) -> tuple[Supplier, ...]: ...
    def create_supplier(self, name: str) -> Supplier: ...
    def rename_supplier(self, supplier_id: str, expected_name: str, name: str) -> Supplier: ...
    def list_supplier_accounts(self, household_id: str) -> tuple[SupplierAccount, ...]: ...
    def create_supplier_account(self, household_id: str, supplier_id: str, account_number: str) -> SupplierAccount: ...
    def list_accounts(self, household_id: str) -> tuple[HouseholdAccount, ...]: ...
    def create_account(self, household_id: str, title: str, supplier_account_id: str | None = None) -> HouseholdAccount: ...
    def create_plan(self, preset_key: str, name: str, supplier_id: str | None = None, rates: dict[str, tuple[TariffRateDefinition, ...]] | None = None) -> HouseholdPlan: ...
    def list_plans(self) -> tuple[HouseholdPlan, ...]: ...
    def get_plan(self, plan_id: str) -> HouseholdPlan: ...
    def copy_plan(self, plan_id: str, name: str, expected_revision: int) -> HouseholdPlan: ...
    def list_services(self, household_id: str) -> tuple[HouseholdService, ...]: ...
    def resolve_service(self, household_id: str, service_id: str, month: str) -> ResolvedService: ...
    def histories(self, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]: ...
    def assign_service(self, household_id: str, service_id: str, effective_month: str, account_id: str, plan_id: str, *, expected_revision: int, submission_supplier_account_id: str | None = None) -> HouseholdService: ...
    def create_service(self, household_id: str, preset_key: str, title: str, effective_month: str, account_id: str, plan_id: str, *, submission_supplier_account_id: str | None = None, bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0, protect_saved_periods: bool = False) -> HouseholdService: ...
    def replace_bindings(self, household_id: str, service_id: str, bindings: tuple[HouseholdComponentBinding, ...], *, expected_revision: int) -> HouseholdService: ...
    def set_activity(self, household_id: str, service_id: str, effective_month: str, active: bool, *, expected_revision: int, protect_saved_periods: bool = False) -> HouseholdService: ...


@dataclass(frozen=True)
class HouseholdServiceQuantities:
    service_id: str
    values: tuple[NamedValue, ...]


@dataclass(frozen=True)
class HouseholdPeriodEditor:
    household_id: str
    month: str
    services: tuple[ResolvedService, ...]
    streams: tuple[StreamSnapshot, ...]
    period_revision: int | None
    quantity_values: tuple[HouseholdServiceQuantities, ...]
    terminal_blockers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class HouseholdStreamInput:
    stream_id: str
    episode_id: str
    values: tuple[ChannelValue, ...]
    month: str | None = None


@dataclass(frozen=True)
class HouseholdChargeSnapshot:
    household_id: str
    month: str
    service_id: str
    account_id: str
    plan_id: str | None
    title: str
    preset_key: str | None
    payment_account_text: str | None
    submission_account_text: str | None
    calculated: Decimal | None
    billed: Decimal | None
    obligation_basis: str
    revision: int
    lines: tuple[ChargeLineSnapshot, ...]
    inputs: tuple[tuple[str, Decimal], ...]
    provenance: str
    catalog_service_id: str | None = None


@dataclass(frozen=True)
class HouseholdPeriodSnapshot:
    household_id: str
    month: str
    revision: int
    charges: tuple[HouseholdChargeSnapshot, ...]


@dataclass(frozen=True)
class HouseholdMeterPreparation:
    household_id: str
    stream_id: str
    action: str
    calendar_month: str
    operation_month: str
    snapshot: StreamSnapshot
    # Configuration is part of retained authority, including other consumers.
    configuration: tuple[tuple[object, ...], ...]
    previous_closed: bool


class HouseholdPeriodStorage(Protocol):
    def editor(self, household_id: str, month: str) -> HouseholdPeriodEditor: ...
    def save(self, expected: HouseholdPeriodEditor, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot: ...
    def read(self, household_id: str, month: str) -> HouseholdPeriodSnapshot: ...
    def list_periods(self, household_id: str) -> tuple[str, ...]: ...
    def definitions(self, household_id: str, month: str) -> tuple[UtilityDefinition, ...]: ...


@dataclass(frozen=True)
class HouseholdResumePreparation:
    household_id: str
    service_id: str
    month: str
    service_revision: int
    required_opening_stream_ids: tuple[str, ...]
    streams: tuple[StreamSnapshot, ...]
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class NamedHouseholdMeterCreation:
    """Create a physical meter without a legacy service classification."""
    stream: MeasurementStream
    name: str


@dataclass(frozen=True)
class HouseholdMeterCreation:
    stream: MeasurementStream
    service_type_id: str
    name: str


@dataclass(frozen=True)
class HouseholdMeterCreationPreparation:
    command: HouseholdMeterCreation
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class NamedHouseholdMeterCreationPreparation:
    command: NamedHouseholdMeterCreation
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class HouseholdMeterConfiguration:
    snapshot: StreamSnapshot
    name: str
    service_type: ServiceType | None
    origin: Literal['legacy', 'explicit']
    revision: int
    capabilities: tuple[MeterCapability, ...]
    pending_final: PendingFinalReading | None = None


class HouseholdMeterStorage(Protocol):
    def prepare_named_creation(self, command: NamedHouseholdMeterCreation) -> 'NamedHouseholdMeterCreationPreparation': ...
    def commit_named_creation(self, expected: 'NamedHouseholdMeterCreationPreparation') -> HouseholdMeterConfiguration: ...
    def list_meters(self, household_id: str) -> tuple[HouseholdMeterConfiguration, ...]: ...
    def prepare_creation(self, command: HouseholdMeterCreation) -> HouseholdMeterCreationPreparation: ...
    def commit_creation(self, expected: HouseholdMeterCreationPreparation) -> HouseholdMeterConfiguration: ...
    def list_streams(self, household_id: str) -> tuple[StreamSnapshot, ...]: ...
    def create_stream(self, stream: MeasurementStream) -> StreamSnapshot: ...
    def prepare(self, household_id: str, stream_id: str, action: str) -> HouseholdMeterPreparation: ...
    def commit(self, expected: HouseholdMeterPreparation, values: tuple[ChannelValue, ...]) -> StreamSnapshot: ...
    def prepare_resume(self, household_id: str, service_id: str, month: str) -> HouseholdResumePreparation: ...
    def commit_resume(self, expected: HouseholdResumePreparation, openings: tuple[tuple[str, tuple[ChannelValue, ...]], ...], *, protect_saved_periods: bool = False) -> HouseholdService: ...


@dataclass(frozen=True)
class QuickReportContext:
    """Original decision inputs for an imported historical quick report."""
    service_key: str
    preset_key: str
    account_key: str
    submission_account_explicit: bool


@dataclass(frozen=True)
class HouseholdBillDetails(UtilityBillDetails):
    """Frozen identity and explicit classification for an instance bill."""
    preset_key: str | None = ''
    household_id: str = ''
    plan_id: str | None = ''
    submission_account_explicit: bool = True
    quick_report_context: QuickReportContext | None = None


@dataclass(frozen=True)
class HouseholdPeriodDetails:
    period: str
    utilities: tuple[HouseholdBillDetails, ...]
    calculated_total: Decimal
    billed_total: Decimal | None
    household_id: str
    household_name: str


def _validate_service_command(method: BillingMethod, plan_id: str | None,
                              bindings: tuple[MeasurementBinding, ...]) -> None:
    from core.households import HouseholdError

    if method not in ('metered', 'fixed', 'monthly_amount'):
        raise HouseholdError('Quantity configuration requires replacement')
    if method == 'monthly_amount':
        if plan_id is not None or bindings:
            raise HouseholdError('Monthly amount cannot have a tariff or bindings')
    elif not plan_id:
        raise HouseholdError('Billing method requires a tariff plan')
    if method == 'fixed' and bindings:
        raise HouseholdError('Fixed method cannot have measurement bindings')


@dataclass(frozen=True)
class ServiceSetup:
    household_id: str
    provider_id: str
    account_id: str
    billing_method: BillingMethod
    effective_month: str
    catalog_service_id: str
    title: str | None = None
    plan_id: str | None = None
    submission_supplier_account_id: str | None = None
    bindings: tuple[MeasurementBinding, ...] = ()
    sort_order: int = 0

    def __post_init__(self):
        from core.households import HouseholdError, validate_month
        validate_month(self.effective_month)
        if not all(value.strip() for value in (self.household_id, self.provider_id, self.account_id, self.catalog_service_id)) or (self.title is not None and not self.title.strip()):
            raise HouseholdError('Incomplete service configuration')
        _validate_service_command(self.billing_method, self.plan_id, self.bindings)


@dataclass(frozen=True)
class ServiceChange:
    household_id: str
    service_id: str
    provider_id: str
    account_id: str
    billing_method: BillingMethod
    effective_month: str
    plan_id: str | None = None
    submission_supplier_account_id: str | None = None
    bindings: tuple[MeasurementBinding, ...] = ()
    # Explicit selection can resolve a null legacy identity; it cannot replace one.
    catalog_service_id: str | None = None

    def __post_init__(self):
        from core.households import HouseholdError, validate_month
        validate_month(self.effective_month)
        if not all(value.strip() for value in (self.household_id, self.service_id, self.provider_id, self.account_id)):
            raise HouseholdError('Incomplete service configuration')
        if self.catalog_service_id is not None and not self.catalog_service_id.strip():
            raise HouseholdError('Catalogue service identity must be nonempty')
        _validate_service_command(self.billing_method, self.plan_id, self.bindings)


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
class ServiceConfigurationPreparation:
    command: ServiceSetup | ServiceChange
    service_revision: int | None
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class UtilityAgreementSetup:
    """Complete atomic setup; catalogue identities already exist before preparation."""
    household_id: str
    service_type_id: str
    offering_id: str
    plan_id: str
    account_id: str
    effective_month: str
    title: str
    bindings: tuple['MeasurementBinding', ...] = ()


@dataclass(frozen=True)
class UtilityAgreementChange:
    household_id: str
    service_id: str
    effective_month: str
    account_id: str
    plan_id: str
    offering_id: str | None
    bindings: tuple[MeasurementBinding, ...]


@dataclass(frozen=True)
class UtilityConfigurationPreparation:
    command: UtilityAgreementSetup | UtilityAgreementChange
    service_revision: int | None
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class UtilityCatalogueCommand:
    operation: str
    record: ServiceType | ProviderOffering | TariffPlan


@dataclass(frozen=True)
class UtilityCataloguePreparation:
    command: UtilityCatalogueCommand
    configuration: tuple[tuple[object, ...], ...]
