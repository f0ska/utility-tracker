"""Household configuration capability, independent of persistence/toolkits."""
# Month and meter values are retained independently of toolkit form widgets.
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from core.catalog import TariffRateDefinition, UtilityDefinition
from core.households import (
    HouseholdAccount,
    HouseholdComponentBinding,
    HouseholdContext,
    HouseholdPlan,
    HouseholdService,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
)
from core.metering import ChannelValue, MeasurementStream
from core.metering_records import Household, StreamSnapshot, Supplier, SupplierAccount
from core.period_workflow import (
    ChargeLineSnapshot,
    NamedValue,
    UtilityBillDetails,
    UtilityPeriodInput,
)
from core.utility_configuration import (
    MeasurementBinding,
    MeterCapability,
    ProviderOffering,
    ServiceType,
    TariffPlan,
)


@dataclass(frozen=True)
class HouseholdMeterServiceConfiguration:
    service: HouseholdService
    origin: Literal['legacy', 'explicit']
    service_type: ServiceType | None
    has_explicit_measurement: bool


class HouseholdStorage(Protocol):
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
    def list_households(self) -> tuple[Household, ...]: ...
    def create_household(self, name: str, address: str | None = None) -> Household: ...
    def list_suppliers(self) -> tuple[Supplier, ...]: ...
    def create_supplier(self, name: str) -> Supplier: ...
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
    def create_service(self, household_id: str, preset_key: str, title: str, effective_month: str, account_id: str, plan_id: str, *, submission_supplier_account_id: str | None = None, bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0) -> HouseholdService: ...
    def replace_bindings(self, household_id: str, service_id: str, bindings: tuple[HouseholdComponentBinding, ...], *, expected_revision: int) -> HouseholdService: ...
    def set_activity(self, household_id: str, service_id: str, effective_month: str, active: bool, *, expected_revision: int) -> HouseholdService: ...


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
    plan_id: str
    title: str
    preset_key: str
    payment_account_text: str | None
    submission_account_text: str | None
    calculated: Decimal | None
    billed: Decimal | None
    obligation_basis: str
    revision: int
    lines: tuple[ChargeLineSnapshot, ...]
    inputs: tuple[tuple[str, Decimal], ...]
    provenance: str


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
class HouseholdMeterCreation:
    stream: MeasurementStream
    service_type_id: str
    name: str


@dataclass(frozen=True)
class HouseholdMeterCreationPreparation:
    command: HouseholdMeterCreation
    configuration: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class HouseholdMeterConfiguration:
    snapshot: StreamSnapshot
    name: str
    service_type: ServiceType | None
    origin: Literal['legacy', 'explicit']
    revision: int
    capabilities: tuple[MeterCapability, ...]


class HouseholdMeterStorage(Protocol):
    def list_meters(self, household_id: str) -> tuple[HouseholdMeterConfiguration, ...]: ...
    def prepare_creation(self, command: HouseholdMeterCreation) -> HouseholdMeterCreationPreparation: ...
    def commit_creation(self, expected: HouseholdMeterCreationPreparation) -> HouseholdMeterConfiguration: ...
    def list_streams(self, household_id: str) -> tuple[StreamSnapshot, ...]: ...
    def create_stream(self, stream: MeasurementStream) -> StreamSnapshot: ...
    def prepare(self, household_id: str, stream_id: str, action: str) -> HouseholdMeterPreparation: ...
    def commit(self, expected: HouseholdMeterPreparation, values: tuple[ChannelValue, ...]) -> StreamSnapshot: ...
    def prepare_resume(self, household_id: str, service_id: str, month: str) -> HouseholdResumePreparation: ...
    def commit_resume(self, expected: HouseholdResumePreparation, openings: tuple[tuple[str, tuple[ChannelValue, ...]], ...]) -> HouseholdService: ...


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
    preset_key: str = ''
    household_id: str = ''
    plan_id: str = ''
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
