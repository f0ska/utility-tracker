from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Literal, Mapping, Protocol

from application.catalogue_storage import ProviderAvailabilityNotice
from core.account_ledger import HouseholdHistoryCharge, HouseholdHistoryFact
from core.households import HouseholdContext
from core.payments import PaymentAmountChoice

__all__ = [
    "HistoryFilter", "HistoryFilterChoice", "HistoryFactRow", "HistoryReversalForm",
    "DashboardGroup", "DashboardAccountSummary",
    "DesktopActionCommand", "HouseholdFinancialForm", "SubmitHouseholdFinancial",
    "PeriodFormMode", "ActionKey", "RefreshTarget", "ReminderTone",
    "ActionTone", "StatusTone", "RowRole", "DecimalField",
    "UtilityFieldGroup", "SubmitPeriod", "PeriodForm", "MutationResult",
    "SubmitBilled", "BilledForm", "PaymentChoiceOption", "SubmitPayment",
    "PaymentForm", "PaymentCancellationItem", "SubmitPaymentCancellation",
    "PaymentCancellationForm", "BalanceAdjustmentKind",
    "SubmitBalanceAdjustment", "BalanceAdjustmentItem",
    "SubmitBalanceAdjustmentCancellation", "BalanceAdjustmentForm",
    "DashboardReminder", "DashboardAmount", "DashboardAction", "DashboardCard",
    "DashboardScreen", "HistoryServiceSummary", "HistoryAction",
    "HistoryPeriod", "HistoryScreen", "DataRow", "DataTable",
    "UtilityDetailsTab", "DetailsScreen", "QuickReportScreen",
    "SubmitExport", "ExportForm", "ExportArtifact", "SaveableWorkbook",
    "FieldProblem", "DesktopWorkflowError", "ValidationError",
    "NotFoundError", "ConflictError",
]


class PeriodFormMode(Enum):
    CREATE = "create"
    AMEND = "amend"


class ActionKey(Enum):
    BILLED = "billed"
    PAY = "pay"
    SKIP = "skip"
    CANCEL_SKIP = "cancel_skip"
    CANCEL_PAYMENT = "cancel_payment"
    DETAILS = "details"


class RefreshTarget(Enum):
    METERS = "meters"
    ACCOUNTS = "accounts"
    DASHBOARD = "dashboard"
    DETAILS = "details"
    HISTORY = "history"
    TARIFFS = "tariffs"


class ReminderTone(Enum):
    INFO = "info"
    WARNING = "warning"


class ActionTone(Enum):
    SECONDARY = "secondary"
    SUCCESS = "success"
    WARNING = "warning"


class StatusTone(Enum):
    NEUTRAL = "neutral"
    PAID = "paid"
    PREPAID = "prepaid"
    UNPAID = "unpaid"
    WARNING = "warning"


class RowRole(Enum):
    DATA = "data"
    TOTAL = "total"


@dataclass(frozen=True)
class DecimalField:
    key: str
    label: str
    unit: str
    initial: Decimal | None
    required: bool
    editable: bool
    lock_reason: str | None = None


@dataclass(frozen=True)
class UtilityFieldGroup:
    service_key: str
    title: str
    fields: tuple[DecimalField, ...]
    can_edit: bool
    reading_status: str | None = None


@dataclass(frozen=True)
class SubmitPeriod:
    period: str
    mode: PeriodFormMode
    values: Mapping[str, str]
    expected_metering_context: tuple[object, ...] | None = None
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class PeriodForm:
    period: str
    mode: PeriodFormMode
    groups: tuple[UtilityFieldGroup, ...]
    expected_metering_context: tuple[object, ...] | None = None
    context: HouseholdContext | None = None

    unavailable_reason: str | None = None

    def submission(self, values: Mapping[str, str]) -> SubmitPeriod:
        return SubmitPeriod(
            self.period, self.mode, MappingProxyType(dict(values)), self.expected_metering_context, self.context,
        )


@dataclass(frozen=True)
class MutationResult:
    notice: str
    refresh: frozenset[RefreshTarget]


@dataclass(frozen=True)
class SubmitBilled:
    period: str
    service_key: str
    amount: str
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None


@dataclass(frozen=True)
class BilledForm:
    period: str
    service_key: str
    utility_title: str
    amount: DecimalField
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None

    def submission(self, amount: str) -> SubmitBilled:
        return SubmitBilled(self.period, self.service_key, amount, self.context, self.financial_state)


@dataclass(frozen=True)
class PaymentChoiceOption:
    choice: PaymentAmountChoice
    label: str
    amount: Decimal | None
    available: bool
    selected: bool
    enables_custom_amount: bool


@dataclass(frozen=True)
class SubmitPayment:
    period: str
    service_key: str
    choice: PaymentAmountChoice
    custom_amount: str = ""
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None


@dataclass(frozen=True)
class PaymentForm:
    period: str
    service_key: str
    utility_title: str
    options: tuple[PaymentChoiceOption, ...]
    custom_amount: DecimalField
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None

    def submission(
        self, choice: PaymentAmountChoice, custom_amount: str = "",
    ) -> SubmitPayment:
        return SubmitPayment(
            self.period, self.service_key, choice, custom_amount, self.context, self.financial_state,
        )


@dataclass(frozen=True)
class PaymentCancellationItem:
    id: int | str
    amount: Decimal
    paid_date: str | None


@dataclass(frozen=True)
class SubmitPaymentCancellation:
    period: str
    service_key: str
    payment_id: int | str
    reason: str
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None


@dataclass(frozen=True)
class PaymentCancellationForm:
    period: str
    service_key: str
    utility_title: str
    payments: tuple[PaymentCancellationItem, ...]
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None

    def submission(self, payment_id, reason):
        return SubmitPaymentCancellation(
            self.period, self.service_key, payment_id, reason, self.context, self.financial_state,
        )


class BalanceAdjustmentKind(Enum):
    CREDIT = "credit"
    DEBT = "debt"


@dataclass(frozen=True)
class SubmitBalanceAdjustment:
    account_key: str
    effective_period: str
    kind: str
    amount: str
    reason: str
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None


@dataclass(frozen=True)
class BalanceAdjustmentItem:
    id: int | str
    period: str
    amount: Decimal
    reason: str


@dataclass(frozen=True)
class SubmitBalanceAdjustmentCancellation:
    account_key: str
    adjustment_id: int | str
    reason: str
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None


@dataclass(frozen=True)
class BalanceAdjustmentForm:
    account_key: str
    account_title: str
    current_balance: Decimal
    effective_period: str
    adjustments: tuple[BalanceAdjustmentItem, ...]
    context: HouseholdContext | None = None
    financial_state: "HouseholdFinancialForm | None" = None

    def submission(self, kind, amount, reason, effective_period=None):
        return SubmitBalanceAdjustment(
            self.account_key,
            (
                self.effective_period
                if effective_period is None
                else effective_period
            ),
            kind, amount, reason, self.context, self.financial_state,
        )

    def cancellation(self, adjustment_id, reason):
        return SubmitBalanceAdjustmentCancellation(
            self.account_key, adjustment_id, reason, self.context, self.financial_state,
        )


@dataclass(frozen=True)
class DashboardReminder:
    title: str
    message: str
    tone: ReminderTone


@dataclass(frozen=True)
class DashboardAmount:
    key: str
    label: str
    value: Decimal | None
    display: str
    selectable: bool
    copyable: bool
    selection_group: str


@dataclass(frozen=True)
class DashboardAction:
    key: ActionKey
    label: str
    tone: ActionTone
    command: "DesktopActionCommand | None" = None


@dataclass(frozen=True)
class DashboardCard:
    service_key: str
    title: str
    description: str
    account_number: str
    account_balance_display: str | None
    status_label: str
    status_tone: StatusTone
    amounts: tuple[DashboardAmount, ...]
    actions: tuple[DashboardAction, ...]
    context: HouseholdContext | None = None
    account_id: str | None = None
    provider_id: str | None = None
    service_type_id: str | None = None


@dataclass(frozen=True)
class DashboardGroup:
    service_type_id: str | None
    title: str
    cards: tuple[DashboardCard, ...]


@dataclass(frozen=True)
class DashboardAccountSummary:
    account_id: str
    title: str
    balance_display: str
    status: str


@dataclass(frozen=True)
class DashboardScreen:
    period: str
    title: str
    reminders: tuple[DashboardReminder, ...]
    cards: tuple[DashboardCard, ...]
    show_quick_report: bool
    show_details: bool
    empty_message: str | None
    selection_policy: str
    selection_summary_label: str
    context: HouseholdContext | None = None
    groups: tuple[DashboardGroup, ...] = ()
    accounts: tuple[DashboardAccountSummary, ...] = ()
    provider_notices: tuple[ProviderAvailabilityNotice, ...] = ()
    has_saved_charge: bool = False


@dataclass(frozen=True)
class GettingStartedProgress:
    providers: bool
    catalogue_services: bool
    tariffs: bool
    meters: bool
    connections: bool
    charges: bool
    tariffs_required: bool
    meters_required: bool


@dataclass(frozen=True)
class HistoryServiceSummary:
    title: str
    status_text: str
    tone: StatusTone
    covered_by_credit: bool = False


@dataclass(frozen=True)
class HistoryAction:
    key: ActionKey
    label: str
    tone: ActionTone
    enabled: bool = True
    disabled_reason: str | None = None
    command: "DesktopActionCommand | None" = None


@dataclass(frozen=True)
class HistoryFilter:
    """Legacy selectors retained for callers; history ignores these values."""
    account_id: str | None = None
    provider_id: str | None = None
    service_type_id: str | None = None
    start_month: str | None = None
    end_month: str | None = None
    unknown_provider: bool = False
    unknown_type: bool = False


@dataclass(frozen=True)
class HistoryFilterChoice:
    identity: str | None
    label: str
    kind: Literal['all', 'unknown', 'id'] = 'id'


@dataclass(frozen=True)
class HistoryFactRow:
    fact: HouseholdHistoryFact
    account_title: str
    kind_label: str
    amount_display: str
    explanation: str
    status: str
    reversible: bool
    is_reversal: bool = False


@dataclass(frozen=True)
class HistoryPeriod:
    period: str
    title: str
    paid_total_display: str
    services: tuple[HistoryServiceSummary, ...]
    actions: tuple[HistoryAction, ...]
    context: HouseholdContext | None = None
    charges: tuple[HouseholdHistoryCharge, ...] = ()
    facts: tuple[HistoryFactRow, ...] = ()
    scope_text: str = "Деталі містять повний збережений період"
    payment_targets: tuple[HistoryAction, ...] = ()


@dataclass(frozen=True)
class HistoryScreen:
    title: str
    periods: tuple[HistoryPeriod, ...]
    empty_message: str | None
    export_label: str
    context: HouseholdContext | None = None
    filters: HistoryFilter = HistoryFilter()
    account_choices: tuple[HistoryFilterChoice, ...] = ()
    provider_choices: tuple[HistoryFilterChoice, ...] = ()
    type_choices: tuple[HistoryFilterChoice, ...] = ()
    accounts: tuple[DashboardAccountSummary, ...] = ()
    filter_explanation: str = ""


@dataclass(frozen=True)
class DataRow:
    values: tuple[str, ...]
    role: RowRole = RowRole.DATA


@dataclass(frozen=True)
class DataTable:
    headers: tuple[str, ...]
    rows: tuple[DataRow, ...]

    def __post_init__(self):
        if any(len(row.values) != len(self.headers) for row in self.rows):
            raise ValueError("Data table row width must match its headers")


@dataclass(frozen=True)
class UtilityDetailsTab:
    title: str
    account_text: str | None
    readings: DataTable | None
    calculation: DataTable | None
    calculation_message: str | None
    totals: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class DetailsScreen:
    period: str
    title: str
    summary: DataTable
    settlements: DataTable
    utilities: tuple[UtilityDetailsTab, ...]
    back_label: str
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class QuickReportItem:
    label: str
    text: str


@dataclass(frozen=True)
class QuickReportCard:
    title: str
    items: tuple[QuickReportItem, ...]


@dataclass(frozen=True)
class QuickReportScreen:
    period: str
    window_title: str
    title: str
    cards: tuple[QuickReportCard, ...]
    copy_label: str
    copied_label: str
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class SubmitExport:
    start_period: str
    end_period: str
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class ExportForm:
    title: str
    prompt: str
    periods: tuple[str, ...]
    default_start: str
    default_end: str
    format_text: str
    export_label: str
    context: HouseholdContext | None = None

    def submission(self, start_period: str, end_period: str) -> SubmitExport:
        return SubmitExport(start_period, end_period, self.context)


@dataclass(frozen=True)
class ExportArtifact:
    workbook: "SaveableWorkbook"
    suggested_filename: str


class SaveableWorkbook(Protocol):
    def save(self, filename) -> None: ...


@dataclass(frozen=True)
class FieldProblem:
    field: str
    message: str


class DesktopWorkflowError(ValueError):
    pass


class ValidationError(DesktopWorkflowError):
    def __init__(self, message, fields=()):
        super().__init__(message)
        self.fields = tuple(fields)


class NotFoundError(DesktopWorkflowError):
    pass


class ConflictError(DesktopWorkflowError):
    pass


@dataclass(frozen=True)
class HouseholdFinancialForm:
    context: HouseholdContext
    account_id: str
    expected_revision: int
    month: str
    service_id: str | None = None
    expected_fact: HouseholdHistoryFact | None = None


@dataclass(frozen=True)
class SubmitHouseholdFinancial:
    form: HouseholdFinancialForm
    action: Literal['payment', 'skip', 'cancel_skip', 'billed', 'adjustment', 'reverse_payment', 'reverse_adjustment']
    amount: Decimal | None = None
    paid_date: str | None = None
    fact_id: str | None = None
    reason: str = ''


@dataclass(frozen=True)
class DesktopActionCommand:
    context: HouseholdContext
    action: ActionKey
    period: str
    service_key: str


@dataclass(frozen=True)
class HistoryReversalForm:
    fact: HouseholdHistoryFact
    account_title: str
    financial_form: HouseholdFinancialForm

    def submission(self, reason: str) -> SubmitHouseholdFinancial:
        return SubmitHouseholdFinancial(self.financial_form, 'reverse_payment' if self.fact.kind == 'payment' else 'reverse_adjustment', fact_id=self.fact.fact_id, reason=reason)
