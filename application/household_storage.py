"""Household configuration capability, independent of persistence/toolkits."""
# Month and meter values are retained independently of toolkit form widgets.
from dataclasses import dataclass
from datetime import date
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
    MeasurementBinding,
    MeterCapability,
    PendingFinalReading,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
)
from core.metering import ChannelValue, MeasurementStream, MissingEndpoint
from core.metering_records import (
    Household,
    HouseholdManagementRow,
    StreamSnapshot,
    SupplierAccount,
)
from core.period_workflow import (
    ChargeLineSnapshot,
    NamedValue,
    UtilityBillDetails,
    UtilityPeriodInput,
)
from core.service_catalogue import ServiceType, TariffMeasurementRole


@dataclass(frozen=True)
class HouseholdMeterServiceConfiguration:
    service: HouseholdService
    origin: Literal['legacy', 'explicit']
    service_type: ServiceType | None
    has_explicit_measurement: bool


@dataclass(frozen=True)
class NewPaymentAccount:
    title: str
    supplier_id: str | None = None
    account_number: str | None = None


@dataclass(frozen=True)
class AccountServiceUse:
    service: HouseholdService
    role: Literal["payment", "submission"]
    status: Literal["current", "previous", "scheduled"]


@dataclass(frozen=True)
class AccountCorrectionState:
    account: HouseholdAccount
    supplier_account: SupplierAccount | None
    uses: tuple[AccountServiceUse, ...]
    active_uses: tuple[AccountServiceUse, ...]


@dataclass(frozen=True)
class AccountReplacementState:
    next_assignment_month: str | None
    old_account: HouseholdAccount
    evidence: tuple[object, ...]


class HouseholdStorage(Protocol):
    def displaced_account_ids(self, household_id: str, service_id: str) -> tuple[str, ...]: ...
    def account_correction_state(self, household_id: str, account_id: str, month: str) -> AccountCorrectionState: ...
    def correct_account(self, context: HouseholdContext, expected: AccountCorrectionState, month: str, title: str, account_number: str | None) -> HouseholdAccount: ...
    def prepare_account_replacement(self, household_id: str, service: HouseholdService, month: str, target: HouseholdAccount | NewPaymentAccount) -> AccountReplacementState: ...
    def replace_payment_account(self, context: HouseholdContext, service: HouseholdService, month: str, target: HouseholdAccount | NewPaymentAccount, expected: AccountReplacementState) -> HouseholdService: ...

    def prepare_service(self, command: 'ServiceSetup | ServiceChange') -> 'ServiceConfigurationPreparation': ...
    def commit_service(self, expected: 'ServiceConfigurationPreparation') -> HouseholdService: ...
    def list_metering_service_configurations(self, household_id: str) -> tuple[HouseholdMeterServiceConfiguration, ...]: ...
    def prepare_utility(self, command: 'UtilityAgreementSetup | UtilityAgreementChange') -> 'UtilityConfigurationPreparation': ...
    def commit_utility(self, expected: 'UtilityConfigurationPreparation') -> HouseholdService: ...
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
class HouseholdSavedReading:
    stream_id: str
    episode_id: str | None
    channel_id: str
    label: str
    unit: str
    value: Decimal
    service_ids: tuple[str, ...]
    observation_kind: str
    lock_reason: str | None = None
    cutover_opening_month: str | None = None
    dependent_accounts: tuple[tuple[str, str], ...] = ()
    tariff_caption: bool = False


@dataclass(frozen=True)
class HouseholdPeriodEditor:
    household_id: str
    month: str
    services: tuple[ResolvedService, ...]
    streams: tuple[StreamSnapshot, ...]
    period_revision: int | None
    quantity_values: tuple[HouseholdServiceQuantities, ...]
    terminal_blockers: tuple[tuple[str, str], ...] = ()
    saved_readings: tuple[HouseholdSavedReading, ...] = ()
    saved_charges: tuple['HouseholdChargeSnapshot', ...] = ()
    stream_revisions: tuple[tuple[str, int], ...] = ()
    unavailable_reason: str | None = None
    tariff_reading_roles: tuple[tuple[str, tuple[TariffMeasurementRole, ...]], ...] = ()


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


@dataclass(frozen=True)
class HouseholdTerminalPreparation:
    household_id: str
    service_id: str
    month: str
    closure_date: date
    resource_stop: bool
    services: tuple[tuple[HouseholdService, str, tuple[str, ...]], ...]
    endpoints: tuple[tuple[str, MissingEndpoint], ...]
    actionable: bool
    authority: tuple[object, ...]


class HouseholdPeriodStorage(Protocol):
    def prepare_provider_handoff(self, command: 'ServiceChange') -> 'ServiceConfigurationPreparation': ...
    def commit_provider_handoff(
        self, expected: 'ServiceConfigurationPreparation', readings: tuple[HouseholdStreamInput, ...],
    ) -> HouseholdService: ...
    def prepare_terminal(
        self, household_id: str, service_id: str, closure_date: date, *, resource_stop: bool,
    ) -> HouseholdTerminalPreparation: ...
    def commit_terminal(
        self, expected: HouseholdTerminalPreparation, readings: tuple[HouseholdStreamInput, ...],
    ) -> None: ...
    def editor(self, household_id: str, month: str) -> HouseholdPeriodEditor: ...

    def reading_editor(self, household_id: str, month: str, *, amend: bool) -> HouseholdPeriodEditor: ...
    def save(self, expected: HouseholdPeriodEditor, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot: ...
    def amend(self, expected: HouseholdPeriodEditor, readings: tuple[HouseholdStreamInput, ...]) -> HouseholdPeriodSnapshot: ...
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
    stream: MeasurementStream
    name: str
    catalog_service_id: str | None = None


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
    catalog_service_id: str | None = None


@dataclass(frozen=True)
class MeterMetadata:
    name: str
    serial_number: str
    zone_names: tuple[str, ...]
    installed_on: date | None
    removed_on: date | None = None


@dataclass(frozen=True)
class MeterReading:
    month: str
    kind: Literal['opening', 'monthly', 'final']
    values: tuple[ChannelValue, ...]


@dataclass(frozen=True)
class MeterInstallation:
    installation_id: str
    snapshot: StreamSnapshot
    metadata: MeterMetadata
    episode_ids: tuple[str, ...]
    history: tuple[MeterReading, ...]
    installed: bool
    pending_finals: tuple[PendingFinalReading, ...]
    configuration: tuple[tuple[object, ...], ...]
    revision: int
    resource_type: str | None = None
    catalog_service_id: str | None = None


@dataclass(frozen=True)
class MeterBindingChoice:
    stream_id: str
    channel_id: str
    caption: str
    unit: str
    role: str


@dataclass(frozen=True)
class MeterBindingComponent:
    component_key: str
    role_key: str
    title: str
    unit: str


@dataclass(frozen=True)
class MeterBindingInstallationChoice:
    installation_id: str
    caption: str
    sources: tuple[MeterCapability, ...]


@dataclass(frozen=True)
class MeterBindingGroup:
    component_keys: tuple[str, ...]
    choices: tuple[MeterBindingInstallationChoice, ...]


@dataclass(frozen=True)
class MeterBindingForm:
    context: HouseholdContext
    service_id: str
    month: str
    bindings: tuple[MeasurementBinding, ...]
    choices: tuple[MeterBindingChoice, ...]
    components: tuple[MeterBindingComponent, ...]
    state: tuple[tuple[object, ...], ...]
    groups: tuple[MeterBindingGroup, ...]


class HouseholdMeterStorage(Protocol):
    def service_meter_requirements_met(self, household: str, service_id: str, month: str) -> bool: ...
    def meter_binding_form(self, context: HouseholdContext, service_id: str, month: str) -> MeterBindingForm: ...
    def submit_meter_bindings(self, form: MeterBindingForm, bindings: tuple[MeasurementBinding, ...]) -> HouseholdService: ...
    def meter_installations(self, household_id: str) -> tuple[MeterInstallation, ...]: ...
    def add_meter_installation(self, household_id: str, month: str, catalog_service_id: str, zone_count: int, metadata: MeterMetadata, openings: tuple[Decimal, ...]) -> MeterInstallation: ...
    def edit_meter_installation(self, household_id: str, expected: MeterInstallation, metadata: MeterMetadata) -> MeterInstallation: ...
    def remove_meter_installation(self, household_id: str, expected: MeterInstallation, month: str, finals: tuple[Decimal, ...], removed_on: date | None) -> MeterInstallation: ...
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
    catalogue_reading_captions: bool = False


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
    # Captured workspace for a connection or switch using physical meter selection.
    installation_context: HouseholdContext | None = None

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
    # Captured workspace for a connection or switch using physical meter selection.
    installation_context: HouseholdContext | None = None
    switch_date: date | None = None

    def __post_init__(self):
        from core.households import HouseholdError, validate_month
        validate_month(self.effective_month)
        if not all(value.strip() for value in (self.household_id, self.service_id, self.provider_id, self.account_id)):
            raise HouseholdError('Incomplete service configuration')
        if self.catalog_service_id is not None and not self.catalog_service_id.strip():
            raise HouseholdError('Catalogue service identity must be nonempty')
        if self.switch_date is not None and (
            type(self.switch_date) is not date or self.switch_date.isoformat()[:7] != self.effective_month
            or self.billing_method != 'metered'
        ):
            raise HouseholdError('Дата зміни має належати місяцю зміни постачальника облікованої послуги')
        _validate_service_command(self.billing_method, self.plan_id, self.bindings)

    @property
    def dated_handoff(self) -> date | None:
        return self.switch_date if self.switch_date is not None and self.switch_date.day > 1 else None


@dataclass(frozen=True)
class ServiceConfigurationPreparation:
    command: ServiceSetup | ServiceChange
    service_revision: int | None
    configuration: tuple[tuple[object, ...], ...]
    handoff: HouseholdTerminalPreparation | None = None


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
