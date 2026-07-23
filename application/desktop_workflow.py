from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from secrets import token_urlsafe
from types import MappingProxyType
from typing import Mapping, Protocol

from core.period_workflow import (
    BilledUpdate,
    CalculationDetailsStatus,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode
from core.services import PaymentStatus
from core.settlement import AccountPeriodSettlementView, SettlementStatus
from core.payments import (
    PaymentAmountChoice,
    PaymentOptions,
    choose_payment_amount,
)
from core.defaults import QuantityDefaultUpdate
from core.accounts import AccountUpdate
from core.tariff_settings import (
    TariffSettingKind,
    collect_tariff_setting_changes,
)
from core.tariff_workflow import RateUpdate
from core.reminders import Reminder, ReminderKind
from constants import UKR_MONTHS
from presentation.quick_report import QuickReportCard, build_quick_report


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


@dataclass(frozen=True)
class SubmitPeriod:
    period: str
    mode: PeriodFormMode
    values: Mapping[str, str]


@dataclass(frozen=True)
class PeriodForm:
    period: str
    mode: PeriodFormMode
    period_editable: bool
    groups: tuple[UtilityFieldGroup, ...]

    def submission(self, values: Mapping[str, str]) -> SubmitPeriod:
        return SubmitPeriod(
            self.period, self.mode, MappingProxyType(dict(values)),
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


@dataclass(frozen=True)
class BilledForm:
    period: str
    service_key: str
    utility_title: str
    amount: DecimalField

    def submission(self, amount: str) -> SubmitBilled:
        return SubmitBilled(self.period, self.service_key, amount)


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


@dataclass(frozen=True)
class PaymentForm:
    period: str
    service_key: str
    utility_title: str
    options: tuple[PaymentChoiceOption, ...]
    custom_amount: DecimalField

    def submission(
        self, choice: PaymentAmountChoice, custom_amount: str = "",
    ) -> SubmitPayment:
        return SubmitPayment(
            self.period, self.service_key, choice, custom_amount,
        )


@dataclass(frozen=True)
class PaymentCancellationItem:
    id: int
    amount: Decimal
    paid_date: str | None


@dataclass(frozen=True)
class SubmitPaymentCancellation:
    period: str
    service_key: str
    payment_id: int
    reason: str


@dataclass(frozen=True)
class PaymentCancellationForm:
    period: str
    service_key: str
    utility_title: str
    payments: tuple[PaymentCancellationItem, ...]

    def submission(self, payment_id, reason):
        return SubmitPaymentCancellation(
            self.period, self.service_key, payment_id, reason,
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


@dataclass(frozen=True)
class BalanceAdjustmentItem:
    id: int
    period: str
    amount: Decimal
    reason: str


@dataclass(frozen=True)
class SubmitBalanceAdjustmentCancellation:
    account_key: str
    adjustment_id: int
    reason: str


@dataclass(frozen=True)
class BalanceAdjustmentForm:
    account_key: str
    account_title: str
    current_balance: Decimal
    effective_period: str
    adjustments: tuple[BalanceAdjustmentItem, ...]

    def submission(self, kind, amount, reason, effective_period=None):
        return SubmitBalanceAdjustment(
            self.account_key, effective_period or self.effective_period,
            kind, amount, reason,
        )

    def cancellation(self, adjustment_id, reason):
        return SubmitBalanceAdjustmentCancellation(
            self.account_key, adjustment_id, reason,
        )


@dataclass(frozen=True)
class SubmitTariffs:
    effective_period: str
    values: Mapping[str, str]
    baseline: Mapping[str, Decimal | None]


@dataclass(frozen=True)
class TariffForm:
    effective_period: str
    fields: tuple[DecimalField, ...]

    def submission(self, values: Mapping[str, str]) -> SubmitTariffs:
        return SubmitTariffs(
            self.effective_period,
            MappingProxyType(dict(values)),
            MappingProxyType({field.key: field.initial for field in self.fields}),
        )


@dataclass(frozen=True)
class RecalculationRequest:
    token: str
    title: str
    message: str
    recalculate_label: str
    save_only_label: str


@dataclass(frozen=True)
class TextField:
    key: str
    label: str
    initial: str
    account_key: str


@dataclass(frozen=True)
class SubmitAccounts:
    values: Mapping[str, str]
    baseline: Mapping[str, str]


@dataclass(frozen=True)
class AccountForm:
    fields: tuple[TextField, ...]

    def submission(self, values: Mapping[str, str]) -> SubmitAccounts:
        return SubmitAccounts(
            MappingProxyType(dict(values)),
            MappingProxyType({field.key: field.initial for field in self.fields}),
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


@dataclass(frozen=True)
class HistoryServiceSummary:
    title: str
    status_text: str
    tone: StatusTone


@dataclass(frozen=True)
class HistoryAction:
    key: ActionKey
    label: str
    tone: ActionTone
    enabled: bool = True
    disabled_reason: str | None = None


@dataclass(frozen=True)
class HistoryPeriod:
    period: str
    title: str
    paid_total_display: str
    services: tuple[HistoryServiceSummary, ...]
    actions: tuple[HistoryAction, ...]


@dataclass(frozen=True)
class HistoryScreen:
    title: str
    periods: tuple[HistoryPeriod, ...]
    empty_message: str | None
    export_label: str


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


@dataclass(frozen=True)
class QuickReportScreen:
    period: str
    window_title: str
    title: str
    cards: tuple[QuickReportCard, ...]
    copy_label: str
    copied_label: str


@dataclass(frozen=True)
class SubmitExport:
    start_period: str
    end_period: str


@dataclass(frozen=True)
class ExportForm:
    title: str
    prompt: str
    periods: tuple[str, ...]
    default_start: str
    default_end: str
    format_text: str
    export_label: str

    def submission(self, start_period: str, end_period: str) -> SubmitExport:
        return SubmitExport(start_period, end_period)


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


class DesktopWorkflow:
    """Framework-neutral desktop workflows shared by GTK and Qt adapters."""

    def __init__(
        self, period_reader, period_editor, period_workflow,
        tariff_settings, tariff_workflow, quantity_defaults, accounts,
        account_ledger, export_builder, clock,
    ):
        self._period_reader = period_reader
        self._period_editor = period_editor
        self._period_workflow = period_workflow
        self._tariff_settings = tariff_settings
        self._tariff_workflow = tariff_workflow
        self._quantity_defaults = quantity_defaults
        self._accounts = accounts
        self._account_ledger = account_ledger
        self._export_builder = export_builder
        self._clock = clock
        self._confirmations = {}

    def account_settlement(self, account_key):
        return self._account_ledger.get(account_key)

    def balance_adjustment_form(self, account_key):
        account = next(
            (item for item in self._accounts.list() if item.key == account_key),
            None,
        )
        if account is None:
            raise NotFoundError(f"Особовий рахунок не знайдено: {account_key}")
        settlement = self._account_ledger.get(account_key)
        effective_period = (
            settlement.periods[0].period if settlement.periods
            else _previous_period(self._clock())
        )
        return BalanceAdjustmentForm(
            account_key, account.title, settlement.balance, effective_period,
            tuple(BalanceAdjustmentItem(
                item.id, item.period, item.amount, item.reason,
            ) for item in self._account_ledger.list_adjustments(account_key)),
        )

    def submit_balance_adjustment(self, command):
        try:
            if (
                len(command.effective_period) != 7
                or command.effective_period[4] != "-"
            ):
                raise ValueError
            year, month = map(int, command.effective_period.split("-"))
            if year < 1 or month not in range(1, 13):
                raise ValueError
        except (ValueError, AttributeError):
            raise ValidationError(
                "Період коригування має формат РРРР-ММ",
                (FieldProblem("balance_adjustment.period", "Формат РРРР-ММ"),),
            )
        try:
            kind = BalanceAdjustmentKind(command.kind)
        except ValueError as error:
            raise ValidationError("Оберіть вид коригування") from error
        amount = _parse_decimal(command.amount, "balance_adjustment.amount")
        if amount is None or amount == 0:
            raise ValidationError(
                "Введіть ненульову суму коригування",
                (FieldProblem("balance_adjustment.amount", "Сума має бути більшою за нуль"),),
            )
        reason = command.reason.strip()
        if not reason:
            raise ValidationError(
                "Вкажіть причину коригування",
                (FieldProblem("balance_adjustment.reason", "Обов’язкове поле"),),
            )
        signed_amount = amount if kind is BalanceAdjustmentKind.CREDIT else -amount
        try:
            self._account_ledger.append_adjustment(
                command.account_key, command.effective_period,
                signed_amount, reason,
            )
        except ValueError as error:
            raise ConflictError("Не вдалося скоригувати баланс") from error
        return MutationResult(
            "Баланс скориговано",
            frozenset({
                RefreshTarget.ACCOUNTS, RefreshTarget.DASHBOARD,
                RefreshTarget.HISTORY, RefreshTarget.DETAILS,
            }),
        )

    def cancel_balance_adjustment(self, command):
        form = self.balance_adjustment_form(command.account_key)
        if command.adjustment_id not in {item.id for item in form.adjustments}:
            raise ConflictError("Обране коригування вже недоступне")
        reason = command.reason.strip()
        if not reason:
            raise ValidationError(
                "Вкажіть причину скасування",
                (FieldProblem("balance_adjustment.cancellation_reason", "Обов’язкове поле"),),
            )
        try:
            self._account_ledger.reverse_adjustment(
                command.account_key, command.adjustment_id, reason,
            )
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати коригування") from error
        return MutationResult(
            "Коригування скасовано",
            frozenset({
                RefreshTarget.ACCOUNTS, RefreshTarget.DASHBOARD,
                RefreshTarget.HISTORY, RefreshTarget.DETAILS,
            }),
        )

    def period_form(self, period=None):
        mode = PeriodFormMode.AMEND if period else PeriodFormMode.CREATE
        period = period or _previous_period(self._clock())
        projection = self._period_editor.load(period)
        groups = []
        for utility in projection.utilities:
            if utility.billing_mode is BillingMode.BILLED_ONLY:
                continue
            if mode is PeriodFormMode.AMEND and not utility.exists_in_period:
                continue
            fields = tuple(
                DecimalField(
                    f"{utility.service_key}.reading.{field.key}",
                    field.title, field.unit, field.value,
                    field.required, field.editable,
                    field.lock_reason,
                )
                for field in utility.readings
            ) + tuple(
                DecimalField(
                    f"{utility.service_key}.quantity.{field.key}",
                    field.title, field.unit,
                    field.value if field.value is not None else field.default,
                    field.required, field.editable,
                    field.lock_reason,
                )
                for field in utility.quantities
            )
            if fields:
                groups.append(UtilityFieldGroup(
                    utility.service_key, utility.title, fields,
                    utility.can_edit,
                ))
        return PeriodForm(period, mode, False, tuple(groups))

    def submit_period(self, command):
        form = self.period_form(
            command.period if command.mode is PeriodFormMode.AMEND else None
        )
        if form.period != command.period:
            raise ValidationError("Період не відповідає поточній формі")
        known = {field.key for group in form.groups for field in group.fields}
        unknown = set(command.values) - known
        if unknown:
            raise ValidationError(
                f"Невідомі поля форми: {', '.join(sorted(unknown))}"
            )
        utilities = []
        for group in form.groups:
            reading_fields = tuple(
                field for field in group.fields
                if field.editable and ".reading." in field.key
            )
            populated_readings = tuple(
                field for field in reading_fields
                if command.values.get(field.key, "").strip()
            )
            if populated_readings and len(populated_readings) != len(reading_fields):
                missing = tuple(
                    FieldProblem(field.key, "Заповніть усі показники лічильника")
                    for field in reading_fields
                    if not command.values.get(field.key, "").strip()
                )
                raise ValidationError(
                    "Показники багатозонного лічильника мають бути повними",
                    missing,
                )
            readings = []
            quantities = []
            for field in group.fields:
                if not field.editable:
                    if field.key in command.values:
                        submitted = _parse_decimal(
                            command.values[field.key], field.key,
                        )
                        if submitted != field.initial:
                            raise ValidationError(
                                "Поле недоступне для редагування",
                                (FieldProblem(
                                    field.key,
                                    field.lock_reason
                                    or "Поле недоступне для редагування",
                                ),),
                            )
                    continue
                raw = command.values.get(field.key, "")
                if field.required and ".quantity." in field.key and not raw.strip():
                    raise ValidationError(
                        "Заповніть усі обов’язкові поля",
                        (FieldProblem(field.key, "Обов’язкове поле"),),
                    )
                value = _parse_decimal(raw, field.key)
                item = NamedValue(field.key.rsplit(".", 1)[-1], value)
                if ".reading." in field.key:
                    readings.append(item)
                else:
                    quantities.append(item)
            if readings or quantities:
                utilities.append(UtilityPeriodInput(
                    group.service_key, tuple(readings), tuple(quantities),
                ))
        try:
            if command.mode is PeriodFormMode.AMEND:
                self._period_workflow.amend_period_inputs(
                    command.period, tuple(utilities),
                )
            else:
                self._period_workflow.save(command.period, tuple(utilities))
        except PeriodCalculationError as error:
            message = str(error)
            if message.startswith("Unknown period:"):
                raise NotFoundError(
                    f"Період {command.period} не знайдено"
                ) from error
            raise ConflictError(
                "Не вдалося зберегти показники через конфлікт даних"
            ) from error
        return MutationResult(
            "Показники збережено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def cancel_confirmation(self, token):
        self._confirmations.pop(token, None)

    def billed_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(
                f"Нарахування не знайдено: {period}/{service_key}"
            )
        return BilledForm(
            period=period,
            service_key=service_key,
            utility_title=details.title,
            amount=DecimalField(
                key="billed.amount",
                label="Сума, нарахована компанією",
                unit="грн",
                initial=details.billed,
                required=True,
                editable=True,
            ),
        )

    def submit_billed(self, command):
        if not command.amount.strip():
            raise ValidationError(
                "Введіть суму нарахування",
                (FieldProblem("billed.amount", "Обов’язкове поле"),),
            )
        amount = _parse_decimal(command.amount, "billed.amount")
        try:
            self._period_workflow.update_charges(
                command.period,
                billed_updates=(BilledUpdate(command.service_key, amount),),
            )
        except PeriodCalculationError as error:
            if str(error).startswith("Unknown utility charge:"):
                raise NotFoundError(
                    f"Нарахування не знайдено: "
                    f"{command.period}/{command.service_key}"
                ) from error
            raise ConflictError("Не вдалося зберегти нарахування") from error
        return MutationResult(
            "Нарахування збережено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def payment_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(f"Платіж не знайдено: {period}/{service_key}")
        calculated = details.calculated
        billed = details.billed
        account = self._account_ledger.get(
            details.account_key or details.service_key
        )
        outstanding = -account.balance if account.balance < 0 else None
        default = (
            PaymentAmountChoice.OUTSTANDING if outstanding is not None
            else PaymentAmountChoice.CALCULATED if calculated is not None
            else PaymentAmountChoice.BILLED if billed is not None
            else PaymentAmountChoice.CUSTOM
        )
        return PaymentForm(
            period=period,
            service_key=service_key,
            utility_title=details.title,
            options=(
                _payment_option(
                    PaymentAmountChoice.OUTSTANDING,
                    "Залишок боргу за рахунком", outstanding, default,
                ),
                _payment_option(
                    PaymentAmountChoice.CALCULATED,
                    "Розрахована програмою", calculated, default,
                ),
                _payment_option(
                    PaymentAmountChoice.BILLED,
                    "Нарахована компанією", billed, default,
                ),
                PaymentChoiceOption(
                    PaymentAmountChoice.CUSTOM,
                    "Інша сума", None, True,
                    default is PaymentAmountChoice.CUSTOM,
                    True,
                ),
            ),
            custom_amount=DecimalField(
                "payment.custom_amount", "Інша сума", "грн",
                None, True, True,
            ),
        )

    def submit_payment(self, command: SubmitPayment) -> MutationResult:
        form = self.payment_form(command.period, command.service_key)
        custom_amount = None
        if command.choice is PaymentAmountChoice.CUSTOM:
            if not command.custom_amount.strip():
                raise ValidationError(
                    "Введіть суму оплати",
                    (FieldProblem(
                        "payment.custom_amount", "Обов’язкове поле",
                    ),),
                )
            custom_amount = _parse_decimal(
                command.custom_amount, "payment.custom_amount",
            )
        try:
            amount = choose_payment_amount(
                PaymentOptions(
                    next(
                        option.amount for option in form.options
                        if option.choice is PaymentAmountChoice.CALCULATED
                    ),
                    next(
                        option.amount for option in form.options
                        if option.choice is PaymentAmountChoice.BILLED
                    ),
                    next(
                        option.amount for option in form.options
                        if option.choice is PaymentAmountChoice.OUTSTANDING
                    ),
                ),
                command.choice,
                custom_amount,
            )
            self._record_payment(
                command.period, command.service_key,
                amount, PaymentStatus.PAID,
            )
        except PeriodCalculationError as error:
            raise ConflictError("Обрана сума оплати недоступна") from error
        return MutationResult(
            "Оплату збережено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def payment_cancellation_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(f"Платіж не знайдено: {period}/{service_key}")
        payments = self._account_ledger.list_payments(period, service_key)
        if not payments:
            raise NotFoundError(f"Активну оплату не знайдено: {period}/{service_key}")
        return PaymentCancellationForm(
            period, service_key, details.title,
            tuple(PaymentCancellationItem(
                item.id, item.amount, item.paid_date,
            ) for item in payments),
        )

    def cancel_payment(self, command):
        form = self.payment_cancellation_form(
            command.period, command.service_key,
        )
        if command.payment_id not in {item.id for item in form.payments}:
            raise ConflictError("Обрана оплата вже недоступна")
        reason = command.reason.strip()
        if not reason:
            raise ValidationError(
                "Вкажіть причину скасування",
                (FieldProblem("payment_cancellation.reason", "Обов’язкове поле"),),
            )
        try:
            self._account_ledger.reverse_payment(
                command.period, command.service_key,
                command.payment_id, reason,
            )
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати оплату") from error
        return MutationResult(
            "Оплату скасовано",
            frozenset({
                RefreshTarget.DASHBOARD, RefreshTarget.HISTORY,
                RefreshTarget.DETAILS,
            }),
        )

    def skip_payment(self, period, service_key):
        self._record_payment(
            period, service_key, Decimal("0"), PaymentStatus.PREPAID,
        )
        return MutationResult(
            "Позначено як аванс / пропущено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def cancel_skip(self, period, service_key):
        try:
            self._account_ledger.reverse_skip(
                period, service_key, "Помилково позначено як пропущене",
            )
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати пропуск") from error
        return MutationResult(
            "Пропуск скасовано",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

    def _record_payment(self, period, service_key, amount, status):
        paid_date = (
            self._clock().date().isoformat()
            if status is PaymentStatus.PAID else None
        )
        try:
            if status is PaymentStatus.PAID:
                self._account_ledger.append_payment(
                    period, service_key, amount, paid_date,
                )
            elif status is PaymentStatus.PREPAID:
                self._account_ledger.append_skip(period, service_key)
            else:
                raise ValueError(
                    f"Unsupported financial mutation: {status.name}"
                )
        except ValueError as error:
            if str(error).startswith("Unknown utility charge:"):
                raise NotFoundError(
                    f"Платіж не знайдено: {period}/{service_key}"
                ) from error
            raise ConflictError("Не вдалося оновити оплату") from error

    def tariff_form(self):
        effective_period = self._clock().strftime("%Y-%m")
        settings = self._tariff_settings.list(effective_period)
        return TariffForm(
            effective_period,
            tuple(DecimalField(
                _tariff_field_key(setting),
                setting.title,
                setting.unit,
                setting.value,
                setting.kind is TariffSettingKind.QUANTITY_DEFAULT,
                True,
            ) for setting in settings),
        )

    def submit_tariffs(self, command):
        settings = self._tariff_settings.list(command.effective_period)
        by_key = {_tariff_field_key(setting): setting for setting in settings}
        if set(command.baseline) != set(by_key):
            raise ConflictError("Форма тарифів застаріла; оновіть її")
        unknown = set(command.values) - set(by_key)
        if unknown:
            raise ValidationError(
                f"Невідомі поля тарифів: {', '.join(sorted(unknown))}"
            )
        changes = []
        for key, setting in by_key.items():
            baseline = command.baseline[key]
            raw = command.values.get(
                key, "" if baseline is None else str(baseline),
            )
            try:
                changes.extend(collect_tariff_setting_changes((
                    (replace(setting, value=baseline), raw),
                )))
            except ValueError as error:
                raise ValidationError(
                    str(error), (FieldProblem(key, str(error)),),
                ) from error
        if not changes:
            return MutationResult(
                "Тарифи не змінилися",
                frozenset({RefreshTarget.TARIFFS}),
            )
        owners = {setting.owner for setting, _value in changes}
        if len(owners) != 1:
            raise ConflictError(
                "Зміни тарифів різних типів потрібно зберегти окремо"
            )
        changes = tuple(changes)
        rate_services = {
            setting.service_key for setting, _value in changes
            if setting.kind is TariffSettingKind.RATE
        }
        if rate_services and self._tariff_settings.has_charges(rate_services):
            token = token_urlsafe(24)
            self._confirmations[token] = (
                "tariff_recalculation", command.effective_period,
                changes, dict(command.baseline),
            )
            return RecalculationRequest(
                token,
                "Зміна тарифів",
                "Перерахувати історичні нарахування за новими тарифами?",
                "Так, перерахувати",
                "Ні, тільки зберегти",
            )
        self._apply_tariff_changes(
            command.effective_period, changes,
            dict(command.baseline), recalculate=False,
        )
        return MutationResult(
            "Тарифи збережено", frozenset({RefreshTarget.TARIFFS})
        )

    def resolve_tariff_recalculation(self, token, recalculate):
        operation = self._confirmations.pop(token, None)
        if operation is None or operation[0] != "tariff_recalculation":
            raise ConflictError("Підтвердження недійсне або вже використане")
        _kind, effective_period, changes, baseline = operation
        self._apply_tariff_changes(
            effective_period, changes, baseline, recalculate=recalculate,
        )
        notice = (
            "Тарифи збережено та історичні нарахування перераховано"
            if recalculate else "Тарифи збережено без перерахунку"
        )
        return MutationResult(
            notice,
            frozenset({
                RefreshTarget.TARIFFS, RefreshTarget.DASHBOARD,
                RefreshTarget.HISTORY,
            }),
        )

    def _apply_tariff_changes(
        self, effective_period, changes, baseline, recalculate,
    ):
        rate_updates = tuple(
            RateUpdate(
                setting.service_key, setting.component_key,
                effective_period, value,
            )
            for setting, value in changes
            if setting.kind is TariffSettingKind.RATE
        )
        default_updates = tuple(
            QuantityDefaultUpdate(
                setting.service_key, setting.component_key, value,
            )
            for setting, value in changes
            if setting.kind is TariffSettingKind.QUANTITY_DEFAULT
        )
        try:
            if rate_updates:
                self._tariff_workflow.apply(
                    rate_updates,
                    recalculate_charges=recalculate,
                    expected_values={
                        (setting.service_key, setting.component_key):
                            baseline[_tariff_field_key(setting)]
                        for setting, _value in changes
                    },
                )
            elif default_updates:
                self._quantity_defaults.save(
                    default_updates,
                    expected_values={
                        (setting.service_key, setting.component_key):
                            baseline[_tariff_field_key(setting)]
                        for setting, _value in changes
                    },
                )
        except (PeriodCalculationError, ValueError) as error:
            raise ConflictError("Не вдалося зберегти тарифи") from error

    def account_form(self):
        return AccountForm(tuple(
            TextField(
                f"account.{account.key}", account.title,
                account.account_number, account.key,
            )
            for account in self._accounts.list()
        ))

    def submit_accounts(self, command):
        current = self._accounts.list()
        by_field = {f"account.{account.key}": account for account in current}
        if set(command.baseline) != set(by_field):
            raise ConflictError("Форма особових рахунків застаріла; оновіть її")
        unknown = set(command.values) - set(by_field)
        if unknown:
            raise ValidationError(
                f"Невідомі поля рахунків: {', '.join(sorted(unknown))}"
            )
        updates = tuple(
            AccountUpdate(account.key, command.values.get(
                field_key, command.baseline[field_key],
            ))
            for field_key, account in by_field.items()
            if command.values.get(
                field_key, command.baseline[field_key],
            ).strip() != command.baseline[field_key].strip()
        )
        if not updates:
            return MutationResult(
                "Особові рахунки не змінилися",
                frozenset({RefreshTarget.ACCOUNTS}),
            )
        try:
            self._accounts.save(
                updates,
                expected_values={
                    update.key: command.baseline[f"account.{update.key}"]
                    for update in updates
                },
            )
        except ValueError as error:
            raise ConflictError("Не вдалося зберегти особові рахунки") from error
        return MutationResult(
            "Особові рахунки збережено",
            frozenset({
                RefreshTarget.ACCOUNTS, RefreshTarget.DASHBOARD,
                RefreshTarget.DETAILS,
            }),
        )

    def dashboard(self):
        now = self._clock()
        current_period = now.strftime("%Y-%m")
        periods = self._period_reader.list_periods()
        period = current_period if current_period in periods else (
            periods[0] if periods else current_period
        )
        details = (
            self._period_reader.get_period_details(period) if periods else None
        )
        utilities = self._period_reader.get_utilities(period) if details else ()
        settlements = {
            account_key: self._account_ledger.get(account_key)
            for account_key in {utility.account_key for utility in utilities}
        }
        reminder_items = list(self._period_reader.get_reminders(now))
        if (
            now.day >= 15
            and self._account_ledger.has_outstanding_before(current_period)
        ):
            reminder_items.append(Reminder(
                kind=ReminderKind.PAYMENT_DUE,
                title="Наближається термін оплати (до 20 числа)!",
                message=(
                    "У вас є неоплачені комунальні послуги "
                    "за попередні періоди."
                ),
            ))
        reminders = tuple(
            DashboardReminder(
                item.title,
                item.message,
                ReminderTone.WARNING if item.kind is ReminderKind.READINGS_MISSING
                else ReminderTone.INFO,
            )
            for item in reminder_items
        )
        return DashboardScreen(
            period=period,
            title=f"Поточний стан на {_period_name(period)}",
            reminders=reminders,
            cards=tuple(
                _dashboard_card(
                    utility,
                    next(
                        (
                            item for item in settlements[utility.account_key].periods
                            if item.period == period
                        ),
                        None,
                    ),
                )
                for utility in utilities
            ),
            show_quick_report=bool(
                details and any(
                    utility.readings for utility in details.utilities
                )
            ),
            show_details=details is not None,
            empty_message=(
                None if details else
                "Немає даних за цей період. Скористайтеся кнопкою "
                "«+ Показники» в бічній панелі ліворуч!"
            ),
            selection_policy="one_per_service",
            selection_summary_label="Обрано до оплати",
        )

    def history(self):
        periods = self._period_reader.list_period_details()
        account_keys = {
            utility.account_key or utility.service_key
            for details in periods for utility in details.utilities
        }
        settlements = {
            account_key: self._account_ledger.get(account_key)
            for account_key in account_keys
        }
        return HistoryScreen(
            title="Історія платежів та показників",
            periods=tuple(
                _history_period(
                    details, settlements,
                )
                for details in periods
            ),
            empty_message=None if periods else "Історія порожня.",
            export_label="Експорт",
        )

    def details(self, period):
        details = self._period_reader.get_period_details(period)
        if details is None:
            raise NotFoundError(f"Період {period} не знайдено")
        utilities = tuple(
            _utility_details_tab(utility) for utility in details.utilities
        )
        account_groups = {}
        for utility in details.utilities:
            account_key = utility.account_key or utility.service_key
            account_groups.setdefault(account_key, []).append(utility)
        settlement_rows = []
        for account_key, account_utilities in account_groups.items():
            settlement = next(
                item for item in self._account_ledger.get(account_key).periods
                if item.period == period
            )
            settlement_rows.append(DataRow((
                " + ".join(utility.title for utility in account_utilities),
                _money_text(settlement.amount),
                _money_text(settlement.recorded_payments),
                _money_text(settlement.credit_applied),
                _balance_text(settlement.balance_as_of_period),
                _settlement_status_text(settlement),
            )))
        summary_rows = tuple(
            DataRow(_summary_row(utility)) for utility in details.utilities
        ) + (DataRow((
                "РАЗОМ", "", "",
                _money_text(details.calculated_total),
                _money_text(details.billed_total),
            ), role=RowRole.TOTAL),)
        return DetailsScreen(
            period=period,
            title=f"Деталі рахунків: {_period_name(period)}",
            summary=DataTable(
                (
                    "Послуга", "Показники", "Тарифні позиції",
                    "Розраховано", "Нараховано",
                ),
                summary_rows,
            ),
            settlements=DataTable(
                (
                    "Рахунок", "Зобов’язання", "Сплачено за період",
                    "Зараховано з переплати", "Баланс після періоду", "Статус",
                ),
                tuple(settlement_rows),
            ),
            utilities=utilities,
            back_label="← Назад",
        )

    def quick_report(self, period):
        details = self._period_reader.get_period_details(period)
        if details is None:
            raise NotFoundError(f"Період {period} не знайдено")
        return QuickReportScreen(
            period=period,
            window_title="Звіт для месенджерів",
            title="Передача показників в один клік",
            cards=build_quick_report(details),
            copy_label="Копіювати",
            copied_label="Скопійовано! ✓",
        )

    def export_form(self):
        periods = tuple(sorted(self._period_reader.list_periods()))
        if not periods:
            raise NotFoundError("Немає записів для експорту")
        return ExportForm(
            title="Налаштування експорту",
            prompt="Виберіть діапазон періодів для експорту:",
            periods=periods,
            default_start=periods[max(0, len(periods) - 12)],
            default_end=periods[-1],
            format_text="Формат файлу: універсальний Excel v2 (.xlsx)",
            export_label="Експортувати",
        )

    def build_export(self, command):
        problems = tuple(
            FieldProblem(field, "Оберіть доступний період")
            for field, value in (
                ("export.start_period", command.start_period),
                ("export.end_period", command.end_period),
            )
            if not isinstance(value, str) or not value
        )
        if problems:
            raise ValidationError("Оберіть діапазон експорту", problems)
        if command.start_period > command.end_period:
            raise ValidationError(
                "Початковий місяць не може бути пізнішим за кінцевий",
                (FieldProblem(
                    "export.start_period",
                    "Оберіть місяць не пізніше кінцевого",
                ),),
            )
        available = set(self._period_reader.list_periods())
        unknown = {
            period for period in (command.start_period, command.end_period)
            if period not in available
        }
        if unknown:
            raise ValidationError("Обраний період недоступний для експорту")
        periods = self._period_reader.list_period_details(
            command.start_period, command.end_period,
        )
        if not periods:
            raise NotFoundError("Не знайдено даних у вибраному діапазоні")
        settlements = []
        settlement_cache = {}
        for details in periods:
            account_groups = {}
            for utility in details.utilities:
                account_key = utility.account_key or utility.service_key
                account_groups.setdefault(account_key, []).append(utility)
            for account_key, utilities in account_groups.items():
                if account_key not in settlement_cache:
                    settlement_cache[account_key] = (
                        self._account_ledger.get(account_key)
                    )
                account = settlement_cache[account_key]
                period_settlement = next(
                    item for item in account.periods
                    if item.period == details.period
                )
                settlements.append(AccountPeriodSettlementView(
                    period=details.period,
                    account_key=account_key,
                    title=" + ".join(utility.title for utility in utilities),
                    account_number=utilities[0].account_number,
                    amount=period_settlement.amount,
                    recorded_payments=period_settlement.recorded_payments,
                    credit_applied=period_settlement.credit_applied,
                    balance=period_settlement.balance_as_of_period,
                    status=period_settlement.status,
                ))
        try:
            workbook = self._export_builder(
                periods, tuple(settlements),
                command.start_period, command.end_period,
            )
        except Exception as error:
            raise ConflictError("Не вдалося сформувати Excel-звіт") from error
        return ExportArtifact(
            workbook=workbook,
            suggested_filename=(
                f"Комуналка_експорт_{command.start_period}_to_"
                f"{command.end_period}.xlsx"
            ),
        )

def _previous_period(now):
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _payment_option(choice, label, amount, default):
    amount_text = f"{amount:.2f} грн" if amount is not None else "-- грн"
    return PaymentChoiceOption(
        choice, f"{label}: {amount_text}", amount,
        amount is not None, choice is default, False,
    )


def _tariff_field_key(setting):
    return (
        f"tariff.{setting.kind.value}."
        f"{setting.service_key}.{setting.component_key}"
    )


def _period_name(period):
    try:
        year, month = map(int, period.split("-"))
        return f"{UKR_MONTHS[month]} {year}"
    except (ValueError, KeyError):
        return period


def _dashboard_card(utility, settlement):
    statuses = {
        SettlementStatus.NO_OBLIGATION: ("Немає нарахування", StatusTone.NEUTRAL),
        SettlementStatus.SETTLED: ("Сплачено", StatusTone.PAID),
        SettlementStatus.COVERED_BY_CREDIT: (
            "Покрито переплатою", StatusTone.PAID,
        ),
        SettlementStatus.SKIPPED: ("Пропущено", StatusTone.PREPAID),
    }
    paid_for_period = (
        settlement.amount > 0
        and settlement.recorded_payments >= settlement.amount
    )
    if paid_for_period:
        status_label, status_tone = "За період сплачено", StatusTone.PAID
        actions = []
        if settlement.balance_as_of_period < 0:
            actions.append(DashboardAction(
                ActionKey.PAY, "Погасити борг", ActionTone.SUCCESS,
            ))
        if settlement.recorded_payments > 0:
            actions.append(DashboardAction(
                ActionKey.CANCEL_PAYMENT, "Скасувати оплату", ActionTone.WARNING,
            ))
    elif settlement.status is SettlementStatus.OUTSTANDING:
        has_allocation = bool(settlement.payments or settlement.credit_applied)
        status_label = "Частково сплачено" if has_allocation else "Не сплачено"
        status_tone = StatusTone.WARNING if has_allocation else StatusTone.UNPAID
        actions = [
            DashboardAction(ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY),
            DashboardAction(ActionKey.PAY, "Сплатити", ActionTone.SUCCESS),
        ]
        if settlement.recorded_payments > 0:
            actions.append(DashboardAction(
                ActionKey.CANCEL_PAYMENT, "Скасувати оплату", ActionTone.WARNING,
            ))
        if not has_allocation:
            actions.append(DashboardAction(
                ActionKey.SKIP, "Пропустити", ActionTone.WARNING,
            ))
    else:
        status_label, status_tone = statuses[settlement.status]
        if settlement.status is SettlementStatus.NO_OBLIGATION:
            actions = [DashboardAction(
                ActionKey.BILLED, "Нараховано", ActionTone.SECONDARY,
            )]
        elif settlement.status is SettlementStatus.SKIPPED:
            actions = [DashboardAction(
                ActionKey.CANCEL_SKIP, "Скасувати пропуск", ActionTone.WARNING,
            )]
        else:
            actions = []
    return DashboardCard(
        service_key=utility.key,
        title=utility.title,
        description=utility.description,
        account_number=utility.account_number,
        account_balance_display=(
            f"Борг рахунку: {-settlement.balance_as_of_period:.2f} грн"
            if settlement.balance_as_of_period < 0 else
            f"Переплата рахунку: {settlement.balance_as_of_period:.2f} грн"
            if settlement.balance_as_of_period > 0 else None
        ),
        status_label=status_label,
        status_tone=status_tone,
        amounts=(
            _dashboard_amount(
                "calculated", "Розраховано програмою", utility.calculated,
                utility.key,
            ),
            _dashboard_amount(
                "billed", "Нараховано компанією", utility.billed, utility.key,
            ),
        ),
        actions=tuple(actions),
    )


def _dashboard_amount(key, label, value, selection_group):
    return DashboardAmount(
        key, label, value,
        f"{value:.2f} грн" if value is not None else "-- грн",
        value is not None,
        value is not None,
        selection_group,
    )


def _history_period(details, settlements):
    account_groups = {}
    for utility in details.utilities:
        account_key = utility.account_key or utility.service_key
        account_groups.setdefault(account_key, []).append(utility)
    period_settlements = {
        account_key: next(
            (item for item in settlements[account_key].periods
             if item.period == details.period),
            None,
        )
        for account_key in account_groups
    }
    return HistoryPeriod(
        period=details.period,
        title=_period_name(details.period),
        paid_total_display=(
            f"{sum((item.recorded_payments for item in period_settlements.values()), Decimal('0')):.2f} грн"
        ),
        services=tuple(
            _history_account(account_groups[account_key], period_settlements[account_key])
            for account_key in account_groups
        ),
        actions=(
            HistoryAction(ActionKey.DETAILS, "Детально", ActionTone.SECONDARY),
        ),
    )


def _history_account(utilities, settlement):
    title = " + ".join(utility.title for utility in utilities)
    if settlement.status is SettlementStatus.SETTLED:
        return HistoryServiceSummary(
            title, f"{settlement.amount:.2f} грн", StatusTone.PAID,
        )
    if settlement.status is SettlementStatus.COVERED_BY_CREDIT:
        return HistoryServiceSummary(
            title, "Покрито переплатою", StatusTone.PAID,
        )
    if settlement.status is SettlementStatus.SKIPPED:
        return HistoryServiceSummary(title, "Пропущено", StatusTone.PREPAID)
    if settlement.status is SettlementStatus.NO_OBLIGATION:
        return HistoryServiceSummary(
            title, "Немає нарахування", StatusTone.NEUTRAL,
        )
    allocated = settlement.payments + settlement.credit_applied
    if allocated:
        return HistoryServiceSummary(
            title, f"Частково: {allocated:.2f} грн", StatusTone.WARNING,
        )
    return HistoryServiceSummary(title, "Не сплачено", StatusTone.UNPAID)


def _summary_row(utility):
    return (
        utility.title,
        _readings_text(utility),
        _rates_text(utility),
        _money_text(utility.calculated),
        _money_text(utility.billed),
    )


def _utility_details_tab(utility):
    readings = None
    if utility.readings:
        readings = DataTable(
            ("Показник", "Поточний", "Попередній", "Різниця"),
            tuple(DataRow(_reading_row(reading)) for reading in utility.readings),
        )
    calculation = None
    calculation_message = None
    if utility.calculation_details is CalculationDetailsStatus.SNAPSHOT:
        calculation = DataTable(
            ("Складова", "Кількість / споживання", "Тариф", "Сума"),
            tuple(DataRow(_calculation_row(line)) for line in utility.lines),
        )
    elif utility.calculation_details is CalculationDetailsStatus.NOT_APPLICABLE:
        calculation_message = (
            "Сума вводиться з рахунку; програмний розрахунок не виконується."
        )
    else:
        calculation_message = (
            "Історична деталізація цього розрахунку не зберігалася."
        )
    return UtilityDetailsTab(
        title=utility.title,
        account_text=_utility_account_text(utility),
        readings=readings,
        calculation=calculation,
        calculation_message=calculation_message,
        totals=(
            ("Розраховано", _money_text(utility.calculated)),
            ("Нараховано", _money_text(utility.billed)),
        ),
    )


def _utility_account_text(utility):
    reading_account_key = getattr(utility, "reading_account_key", "")
    reading_account_number = getattr(utility, "reading_account_number", "")
    if reading_account_key and reading_account_key != utility.account_key:
        lines = []
        if utility.account_number:
            lines.append(
                f"Платіжний особовий рахунок: {utility.account_number}"
            )
        if reading_account_number:
            lines.append(
                "Особовий рахунок подання показників: "
                f"{reading_account_number}"
            )
        return "\n".join(lines) or None
    if utility.account_number:
        return f"Особовий рахунок: {utility.account_number}"
    return None


def _settlement_status_text(settlement):
    if settlement.status is SettlementStatus.OUTSTANDING:
        return (
            "Частково сплачено"
            if settlement.payments or settlement.credit_applied
            else "Не сплачено"
        )
    return {
        SettlementStatus.NO_OBLIGATION: "Немає нарахування",
        SettlementStatus.SETTLED: "Сплачено",
        SettlementStatus.COVERED_BY_CREDIT: "Покрито переплатою",
        SettlementStatus.SKIPPED: "Пропущено",
    }[settlement.status]


def _reading_row(reading):
    unit = f" {reading.unit}" if reading.unit else ""
    current = f"{_decimal_text(reading.value)}{unit}"
    if reading.previous is None:
        previous = difference = "—"
    else:
        previous = f"{_decimal_text(reading.previous)}{unit}"
        difference = f"{_decimal_text(reading.value - reading.previous)}{unit}"
    return reading.title, current, previous, difference


def _calculation_row(line):
    quantity = _decimal_text(line.quantity)
    if line.quantity is not None and line.unit:
        quantity += f" {line.unit}"
    rate = f"{_decimal_text(line.rate)} грн"
    if line.unit:
        rate += f"/{line.unit}"
    return line.title, quantity, rate, _money_text(line.amount)


def _readings_text(utility):
    if not utility.readings:
        return "—"
    return "\n".join(
        f"{reading.title}: {_decimal_text(reading.value)} {reading.unit}".rstrip()
        for reading in utility.readings
    )


def _rates_text(utility):
    if utility.calculation_details is CalculationDetailsStatus.NOT_APPLICABLE:
        return "За рахунком"
    if utility.calculation_details is CalculationDetailsStatus.UNAVAILABLE_LEGACY:
        return "Історична деталізація недоступна"
    return "\n".join(
        f"{line.title}: {_decimal_text(line.rate)}"
        + (f" грн/{line.unit}" if line.unit else " грн")
        for line in utility.lines
    )


def _money_text(value):
    return "—" if value is None else f"{value:.2f} грн"


def _balance_text(value):
    if value < 0:
        return f"Борг: {-value:.2f} грн"
    if value > 0:
        return f"Переплата: {value:.2f} грн"
    return "0.00 грн"


def _decimal_text(value):
    return "—" if value is None else format(value.normalize(), "f")


def _parse_decimal(raw, field_key):
    text = raw.strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise ValidationError(
            f"Некоректне числове значення: {field_key}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        ) from error
    if not value.is_finite() or value < 0:
        raise ValidationError(
            f"Некоректне числове значення: {field_key}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        )
    return value
