from decimal import Decimal

from application.desktop_contract import (
    BalanceAdjustmentForm,
    BalanceAdjustmentItem,
    BalanceAdjustmentKind,
    BilledForm,
    ConflictError,
    DecimalField,
    FieldProblem,
    HistoryReversalForm,
    HouseholdFinancialForm,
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
from core.households import HouseholdConflictError, HouseholdError, validate_month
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


def _household_financial_call(operation):
    """Translate only known household financial rejections at the desktop seam."""
    try:
        return operation()
    except HouseholdConflictError as error:
        raise ConflictError('Дані змінилися; відкрийте форму знову') from error
    except PeriodCalculationError as error:
        raise ConflictError('Обрана сума або розрахунок недоступні; відкрийте форму знову') from error
    except HouseholdError as error:
        raise ValidationError('Некоректні або неповні фінансові дані оселі') from error


class DesktopHouseholdBillingWorkflow:
    """Retained finance commands; the selection owner rejects stale contexts."""
    def __init__(self, selection, ledger_factory):
        self.selection = selection
        self.ledger_factory = ledger_factory

    def financial_form(self, month, *, account_id=None, service_id=None):
        def operation():
            household = self.selection.require_context(self.selection.context)
            ledger = self.ledger_factory(household)
            account, revision = ledger.financial_form_state(month, account_id=account_id, service_id=service_id)
            return HouseholdFinancialForm(self.selection.context, account, revision, month, service_id)
        return _household_financial_call(operation)

    def submit_financial(self, command):
        def operation():
            household = self.selection.require_context(command.form.context)
            return self.ledger_factory(household).submit(command)
        return _household_financial_call(operation)

    def history_reversal_form(self, context, account_id, kind, fact_id):
        def operation():
            household = self.selection.require_context(context)
            ledger = self.ledger_factory(household)
            snapshot = ledger.history_snapshot()
            fact = next((f for f in snapshot.facts if f.account_id == account_id and f.kind == kind and f.fact_id == fact_id and f.reversal is None), None)
            if fact is None:
                raise HouseholdConflictError('Active fact unavailable')
            account = next(a for a in snapshot.accounts if a.account_id == account_id)
            _, revision = ledger.financial_form_state(fact.effective_month, account_id=account_id)
            title = ' · '.join(filter(None, (account.provider_name, account.account_number, account.title)))
            return HistoryReversalForm(fact, title, HouseholdFinancialForm(context, account_id, revision, fact.effective_month, expected_fact=fact))
        return _household_financial_call(operation)

    def account_settlement(self, context, account_id):
        def operation():
            household = self.selection.require_context(context)
            return self.ledger_factory(household).get(account_id)
        return _household_financial_call(operation)

    def account_payments(self, context, account_id):
        def operation():
            household = self.selection.require_context(context)
            return self.ledger_factory(household).list_payments(account_id)
        return _household_financial_call(operation)

    def account_adjustments(self, context, account_id):
        def operation():
            household = self.selection.require_context(context)
            return self.ledger_factory(household).list_adjustments(account_id)
        return _household_financial_call(operation)


class HouseholdDesktopBilling(DesktopBillingWorkflow):
    """Existing desktop forms backed by retained household financial commands."""

    def __init__(self, selection, finance, reader, ledger, clock):
        self.selection = selection
        self.finance = finance
        self._period_reader = reader
        self._account_ledger = ledger
        self._clock = clock

    def _state(self, month, service=None, account=None):
        return self.finance.financial_form(month, service_id=service, account_id=account)

    def _submit(self, command, action, **values):
        from application.desktop_contract import SubmitHouseholdFinancial
        from core.households import HouseholdError

        state = command.financial_state
        if state is None or state.context != command.context:
            raise HouseholdError('Missing retained financial context')
        if hasattr(command, 'service_key') and (state.service_id != command.service_key or state.month != command.period):
            raise HouseholdError('Foreign financial charge')
        if hasattr(command, 'account_key') and state.account_id != command.account_key:
            raise HouseholdError('Foreign financial account')
        self.finance.submit_financial(SubmitHouseholdFinancial(state, action, **values))
        return MutationResult('Збережено', _account_refresh())

    def billed_form(self, period, service_key):
        from dataclasses import replace
        return replace(super().billed_form(period, service_key), context=self.selection.context, financial_state=self._state(period, service_key))

    def submit_billed(self, command):
        if not command.amount.strip():
            raise ValidationError('Введіть суму нарахування', (FieldProblem('billed.amount', 'Обов’язкове поле'),))
        return self._submit(command, 'billed', amount=parse_decimal(command.amount, 'billed.amount'))

    def payment_form(self, period, service_key):
        from dataclasses import replace
        return replace(super().payment_form(period, service_key), context=self.selection.context, financial_state=self._state(period, service_key))

    def submit_payment(self, command):
        form = self.payment_form(command.period, command.service_key)
        if command.choice is PaymentAmountChoice.CUSTOM and not command.custom_amount.strip():
            raise ValidationError('Введіть суму оплати', (FieldProblem('payment.custom_amount', 'Обов’язкове поле'),))
        custom = parse_decimal(command.custom_amount, 'payment.custom_amount') if command.choice is PaymentAmountChoice.CUSTOM else None
        amount = choose_payment_amount(PaymentOptions(_option_amount(form, PaymentAmountChoice.CALCULATED), _option_amount(form, PaymentAmountChoice.BILLED), _option_amount(form, PaymentAmountChoice.OUTSTANDING)), command.choice, custom)
        return self._submit(command, 'payment', amount=amount, paid_date=self._clock().date().isoformat())

    def payment_cancellation_form(self, period, service_key):
        state = self._state(period, service_key)
        details = self._period_reader.get_utility_details(period, service_key)
        payments = tuple(p for p in self._account_ledger.list_payments(state.account_id) if p.source_month == period and p.service_id == service_key)
        if not payments:
            raise NotFoundError('Активну оплату не знайдено')
        return PaymentCancellationForm(period, service_key, details.title, tuple(PaymentCancellationItem(p.fact_id, p.amount, p.paid_date) for p in payments), state.context, state)

    def cancel_payment(self, command):
        reason = self._reason(command.reason, 'payment_cancellation.reason')
        return self._submit(command, 'reverse_payment', fact_id=command.payment_id, reason=reason)

    def skip_payment(self, period, service_key):
        from application.desktop_contract import SubmitHouseholdFinancial
        self.finance.submit_financial(SubmitHouseholdFinancial(self._state(period, service_key), 'skip'))
        return MutationResult('Пропущено', _account_refresh())

    def cancel_skip(self, period, service_key):
        from application.desktop_contract import SubmitHouseholdFinancial
        self.finance.submit_financial(SubmitHouseholdFinancial(self._state(period, service_key), 'cancel_skip', reason='Помилково позначено як пропущене'))
        return MutationResult('Пропуск скасовано', _account_refresh())

    def balance_adjustment_form(self, account_key):
        account = next((a for a in self.selection.storage.list_accounts(self.selection.require_context(self.selection.context)) if a.account_id == account_key), None)
        if account is None:
            raise NotFoundError('Особовий рахунок не знайдено')
        month = previous_period(self._clock())
        state = self._state(month, account=account_key)
        return BalanceAdjustmentForm(account_key, account.title, self._account_ledger.get(account_key).balance, month, tuple(BalanceAdjustmentItem(a.fact_id, a.month, a.amount, a.reason) for a in self._account_ledger.list_adjustments(account_key)), state.context, state)

    def submit_balance_adjustment(self, command):
        from dataclasses import replace

        from core.households import HouseholdError
        if command.financial_state is None:
            raise HouseholdError('Missing retained financial context')
        try:
            validate_month(command.effective_period)
        except HouseholdError as error:
            raise ValidationError('Період коригування має формат РРРР-ММ', (FieldProblem('balance_adjustment.period', 'Формат РРРР-ММ'),)) from error
        try:
            kind = BalanceAdjustmentKind(command.kind)
        except ValueError as error:
            raise ValidationError('Оберіть вид коригування') from error
        reason = self._reason(command.reason, 'balance_adjustment.reason')
        amount = parse_decimal(command.amount, 'balance_adjustment.amount')
        if amount is None or amount <= 0:
            raise ValidationError('Введіть додатну суму', (FieldProblem('balance_adjustment.amount', 'Сума має бути більшою за нуль'),))
        command = replace(command, financial_state=replace(command.financial_state, month=command.effective_period))
        return self._submit(command, 'adjustment', amount=amount if kind is BalanceAdjustmentKind.CREDIT else -amount, reason=reason)

    def cancel_balance_adjustment(self, command):
        reason = self._reason(command.reason, 'balance_adjustment.cancellation_reason')
        return self._submit(command, 'reverse_adjustment', fact_id=command.adjustment_id, reason=reason)

    @staticmethod
    def _reason(value, field):
        reason = value.strip()
        if not reason:
            raise ValidationError('Вкажіть причину', (FieldProblem(field, 'Обов’язкове поле'),))
        return reason
