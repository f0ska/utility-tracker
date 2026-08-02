from decimal import Decimal

from application.desktop_contract import (
    BalanceAdjustmentForm,
    BalanceAdjustmentItem,
    BalanceAdjustmentKind,
    BilledForm,
    ConflictError,
    DecimalField,
    FieldProblem,
    MutationResult,
    NotFoundError,
    PaymentCancellationForm,
    PaymentCancellationItem,
    PaymentChoiceOption,
    PaymentForm,
    RefreshTarget,
    ValidationError,
)
from application.desktop_support import parse_decimal, payment_due_date, previous_period
from core.payments import PaymentAmountChoice, PaymentOptions, choose_payment_amount
from core.period_workflow import BilledUpdate, PeriodCalculationError
from core.services import PaymentStatus
from core.settlement import SettlementStatus


class DesktopBillingWorkflow:
    """Billing, payments, and account-balance mutations."""

    def __init__(self, period_reader, period_workflow, accounts, account_ledger, clock):
        self._period_reader = period_reader
        self._period_workflow = period_workflow
        self._accounts = accounts
        self._account_ledger = account_ledger
        self._clock = clock

    def account_settlement(self, account_key):
        return self._account_ledger.get(account_key)

    def balance_adjustment_form(self, account_key):
        account = next((item for item in self._accounts.list() if item.key == account_key), None)
        if account is None:
            raise NotFoundError(f"Особовий рахунок не знайдено: {account_key}")
        settlement = self._account_ledger.get(account_key)
        effective_period = settlement.periods[0].period if settlement.periods else previous_period(self._clock())
        return BalanceAdjustmentForm(
            account_key, account.title, settlement.balance, effective_period,
            tuple(BalanceAdjustmentItem(item.id, item.period, item.amount, item.reason)
                  for item in self._account_ledger.list_adjustments(account_key)),
        )

    def submit_balance_adjustment(self, command):
        try:
            if len(command.effective_period) != 7 or command.effective_period[4] != "-":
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
        amount = parse_decimal(command.amount, "balance_adjustment.amount")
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
        try:
            self._account_ledger.append_adjustment(
                command.account_key, command.effective_period,
                amount if kind is BalanceAdjustmentKind.CREDIT else -amount, reason,
            )
        except ValueError as error:
            raise ConflictError("Не вдалося скоригувати баланс") from error
        return MutationResult("Баланс скориговано", _account_refresh())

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
            self._account_ledger.reverse_adjustment(command.account_key, command.adjustment_id, reason)
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати коригування") from error
        return MutationResult("Коригування скасовано", _account_refresh())

    def billed_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(f"Нарахування не знайдено: {period}/{service_key}")
        return BilledForm(period, service_key, details.title, DecimalField(
            "billed.amount", "Сума, нарахована компанією", "грн", details.billed,
            True, True,
        ))

    def submit_billed(self, command):
        if not command.amount.strip():
            raise ValidationError("Введіть суму нарахування", (FieldProblem("billed.amount", "Обов’язкове поле"),))
        amount = parse_decimal(command.amount, "billed.amount")
        try:
            self._period_workflow.update_charges(
                command.period, billed_updates=(BilledUpdate(command.service_key, amount),),
            )
        except PeriodCalculationError as error:
            if str(error).startswith("Unknown utility charge:"):
                raise NotFoundError(f"Нарахування не знайдено: {command.period}/{command.service_key}") from error
            raise ConflictError("Не вдалося зберегти нарахування") from error
        return MutationResult("Нарахування збережено", _period_refresh())

    def payment_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(f"Платіж не знайдено: {period}/{service_key}")
        account = self._account_ledger.get(details.account_key or details.service_key)
        outstanding = _outstanding_amount(
            account, period, self._clock().date(),
        )
        calculated, billed = details.calculated, details.billed
        default = (PaymentAmountChoice.OUTSTANDING if outstanding is not None
                   else PaymentAmountChoice.CALCULATED if calculated is not None
                   else PaymentAmountChoice.BILLED if billed is not None
                   else PaymentAmountChoice.CUSTOM)
        options = []
        if outstanding is not None:
            options.append(_payment_option(
                PaymentAmountChoice.OUTSTANDING,
                "Залишок боргу за рахунком",
                outstanding,
                default,
            ))
        options.extend((
            _payment_option(PaymentAmountChoice.CALCULATED, "Розрахована програмою", calculated, default),
            _payment_option(PaymentAmountChoice.BILLED, "Нарахована компанією", billed, default),
            PaymentChoiceOption(PaymentAmountChoice.CUSTOM, "Інша сума", None, True, default is PaymentAmountChoice.CUSTOM, True),
        ))
        return PaymentForm(
            period, service_key, details.title, tuple(options),
            DecimalField("payment.custom_amount", "Інша сума", "грн", None, True, True),
        )

    def submit_payment(self, command):
        form = self.payment_form(command.period, command.service_key)
        custom_amount = None
        if command.choice is PaymentAmountChoice.CUSTOM:
            if not command.custom_amount.strip():
                raise ValidationError("Введіть суму оплати", (FieldProblem("payment.custom_amount", "Обов’язкове поле"),))
            custom_amount = parse_decimal(command.custom_amount, "payment.custom_amount")
        try:
            amount = choose_payment_amount(PaymentOptions(
                _option_amount(form, PaymentAmountChoice.CALCULATED),
                _option_amount(form, PaymentAmountChoice.BILLED),
                _option_amount(form, PaymentAmountChoice.OUTSTANDING),
            ), command.choice, custom_amount)
            self._record_payment(command.period, command.service_key, amount, PaymentStatus.PAID)
        except PeriodCalculationError as error:
            raise ConflictError("Обрана сума оплати недоступна") from error
        return MutationResult("Оплату збережено", _period_refresh())

    def payment_cancellation_form(self, period, service_key):
        details = self._period_reader.get_utility_details(period, service_key)
        if details is None:
            raise NotFoundError(f"Платіж не знайдено: {period}/{service_key}")
        payments = self._account_ledger.list_payments(period, service_key)
        if not payments:
            raise NotFoundError(f"Активну оплату не знайдено: {period}/{service_key}")
        return PaymentCancellationForm(period, service_key, details.title, tuple(
            PaymentCancellationItem(item.id, item.amount, item.paid_date) for item in payments
        ))

    def cancel_payment(self, command):
        form = self.payment_cancellation_form(command.period, command.service_key)
        if command.payment_id not in {item.id for item in form.payments}:
            raise ConflictError("Обрана оплата вже недоступна")
        reason = command.reason.strip()
        if not reason:
            raise ValidationError("Вкажіть причину скасування", (FieldProblem("payment_cancellation.reason", "Обов’язкове поле"),))
        try:
            self._account_ledger.reverse_payment(command.period, command.service_key, command.payment_id, reason)
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати оплату") from error
        return MutationResult("Оплату скасовано", frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS}))

    def skip_payment(self, period, service_key):
        self._record_payment(period, service_key, Decimal("0"), PaymentStatus.PREPAID)
        return MutationResult("Позначено як аванс / пропущено", _period_refresh())

    def cancel_skip(self, period, service_key):
        try:
            self._account_ledger.reverse_skip(period, service_key, "Помилково позначено як пропущене")
        except ValueError as error:
            raise ConflictError("Не вдалося скасувати пропуск") from error
        return MutationResult("Пропуск скасовано", _period_refresh())

    def _record_payment(self, period, service_key, amount, status):
        paid_date = self._clock().date().isoformat() if status is PaymentStatus.PAID else None
        try:
            if status is PaymentStatus.PAID:
                self._account_ledger.append_payment(period, service_key, amount, paid_date)
            elif status is PaymentStatus.PREPAID:
                self._account_ledger.append_skip(period, service_key)
            else:
                raise ValueError(f"Unsupported financial mutation: {status.name}")
        except ValueError as error:
            if str(error).startswith("Unknown utility charge:"):
                raise NotFoundError(f"Платіж не знайдено: {period}/{service_key}") from error
            raise ConflictError("Не вдалося оновити оплату") from error


def _payment_option(choice, label, amount, default):
    amount_text = f"{amount:.2f} грн" if amount is not None else "-- грн"
    return PaymentChoiceOption(choice, f"{label}: {amount_text}", amount, amount is not None, choice is default, False)


def _option_amount(form, choice):
    return next((option.amount for option in form.options if option.choice is choice), None)


def _has_outstanding_through(account, through_period):
    return any(
        item.status is SettlementStatus.OUTSTANDING
        and item.period <= through_period
        for item in account.periods
    )


def _outstanding_amount(account, through_period, today):
    settlement = next(
        (
            item for item in reversed(account.periods)
            if item.period <= through_period
        ),
        None,
    )
    if (
        settlement is None
        or settlement.balance_as_of_period >= 0
        or today <= payment_due_date(through_period)
        or not _has_outstanding_through(account, through_period)
    ):
        return None
    return -settlement.balance_as_of_period


def _period_refresh():
    return frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY})


def _account_refresh():
    return frozenset({RefreshTarget.ACCOUNTS, RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS})
