"""The ledger page of one payment account and its forms."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date

from application.desktop.contract import (
    BalanceAdjustmentKind,
    FieldProblem,
    HistoryFactRow,
    SubmitHouseholdFinancial,
    ValidationError,
)
from application.desktop.household_contract import AccountCorrectionForm
from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from application.desktop.support import parse_decimal
from core.households import HouseholdContext, HouseholdError, validate_month
from presentation.household_display import distinct_labels
from presentation.views import Editor, Listing, Page

from .account_labels import balance_label

BACK_CAPTION = '← Назад'
OPERATIONS = (('', 'Усі операції'), ('payment', 'Платежі'), ('adjustment', 'Коригування'))


def required_reason(text: str, field_key: str) -> str:
    reason = text.strip()
    if not reason:
        raise ValidationError('Вкажіть причину скасування', (FieldProblem(field_key, 'Обов’язкове поле'),))
    return reason


def _fact_date(row: HistoryFactRow) -> str | None:
    return row.fact.paid_date if row.fact.kind == 'payment' else row.fact.created_at[:10]


def _invalid(field_key: str, message: str) -> ValidationError:
    return ValidationError(message, (FieldProblem(field_key, message),))


class HouseholdAccountScreen:
    def __init__(
        self, workflows: DesktopWorkflows, view: Page, on_success: Callable[[], None], *, back: Callable[[], None],
    ):
        self.workflows = workflows
        self.view = view
        self.on_success = on_success
        self.back = back
        self.context: HouseholdContext | None = None
        self.account_id: str | None = None
        self.parent_title: str | None = None
        self._reset_filters()
        view.start('')

    def _reset_filters(self) -> None:
        self.filters_expanded = False
        self.operation = self.period = ''

    def show(self, context: HouseholdContext, account_id: str, *, parent_title: str | None = None) -> None:
        self.workflows.validate_context(context)
        self.context = context
        self.account_id = account_id
        self.parent_title = parent_title
        self._reset_filters()
        self.refresh()

    def forget(self) -> None:
        """Show no account at the next refresh."""
        self.context = None

    def changed(self) -> None:
        self.refresh()
        self.on_success()

    def _editor(self, title: str) -> Editor:
        return self.view.new_editor(title, self.changed, dismiss=None)

    def refresh(self) -> None:
        view = self.view
        context, account_id = self.context, self.account_id
        if context is None or account_id is None or context != self.workflows.context:
            self.account_id = None
            view.start('')
            return
        if all(account.account_id != account_id for account in self.workflows.list_accounts()):
            view.start('Рахунок недоступний', parent_title=self.parent_title)
            view.add_command('back', BACK_CAPTION, self.back)
            return
        form = self.workflows.account_correction_form(context, account_id)
        view.start(form.account.title, parent_title=self.parent_title)
        view.add_command('back', BACK_CAPTION, self.back)
        view.add_menu_command('correct', 'Редагувати реквізити', lambda: self.correct(context, account_id))
        self._add_summary(context, account_id, form)
        self._add_ledger(context, account_id)

    def _add_summary(self, context: HouseholdContext, account_id: str, form: AccountCorrectionForm) -> None:
        view = self.view
        title = None
        if link := form.supplier_account:
            providers = distinct_labels([(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
            title = providers[link.supplier_id]
        card = view.add_card(title, compact=True)
        if link:
            card.add_text(f'Номер рахунку: {link.account_number}')
        card.add_text(balance_label(self.workflows.account_settlement(account_id)), strong=True)
        uses: dict[str, set[str]] = {}
        for use in form.active_uses:
            uses.setdefault(use.service.service_id, set()).add(use.role)
        if sum('payment' in roles for roles in uses.values()) > 1:
            card.add_text('Спільний рахунок')
        card.add_command('payment', 'Записати платіж', lambda: self.payment(context, account_id), role='primary')
        card.add_command('adjustment', 'Скоригувати баланс', lambda: self.adjustment(context, account_id))
        if uses:
            services = distinct_labels([(s.service_id, s.title) for s in self.workflows.list_services()])
            captions = {'payment': 'Оплата', 'submission': 'Подання показників'}
            view.add_heading('Пов’язані послуги')
            view.add_table(
                ('Послуга', 'Призначення рахунку'),
                [(services[service_id], ' · '.join(captions[role] for role in captions if role in roles))
                 for service_id, roles in uses.items()],
                expanding_columns=(0, 1),
            )

    # Ledger

    def _add_ledger(self, context: HouseholdContext, account_id: str) -> None:
        rows = [row for period in self.workflows.history().periods for row in period.facts
                if not row.is_reversal and row.fact.account_id == account_id]
        rows.sort(key=lambda row: (_fact_date(row) or '', row.fact.created_at,
                                   row.fact.effective_month, row.fact.kind, row.fact.fact_id),
                  reverse=True)
        months = sorted({row.fact.effective_month for row in rows}, reverse=True)
        if self.period not in months:
            self.period = ''
        listing = self.view.add_listing(
            'Історія операцій', expanded=self.filters_expanded, on_expanded=self._remember_expanded,
        )

        def filter_operation(operation: str | None) -> None:
            self.operation = operation or ''
            self._show_rows(listing, context, rows)

        def filter_period(period: str | None) -> None:
            self.period = period or ''
            self._show_rows(listing, context, rows)

        listing.add_filter('operation', 'Операція', OPERATIONS, self.operation, filter_operation)
        listing.add_filter('period', 'Розрахунковий період',
                           [('', 'Усі періоди'), *((month, month) for month in months)], self.period, filter_period)
        self._show_rows(listing, context, rows)

    def _remember_expanded(self, expanded: bool) -> None:
        self.filters_expanded = expanded

    def _show_rows(self, listing: Listing, context: HouseholdContext, rows: list[HistoryFactRow]) -> None:
        listing.set_filters_caption('Фільтри · Активні' if self.operation or self.period else 'Фільтри')
        shown = [row for row in rows if self.operation in ('', row.fact.kind)
                 and self.period in ('', row.fact.effective_month)]
        if not shown:
            listing.show_text('За цими фільтрами операцій немає' if rows else 'Операцій ще немає')
            return
        table = listing.show_table(
            ('Дата', 'Період', 'Операція', 'Сума, грн', 'Стан', 'Дії'),
            [(_fact_date(row) or 'Невідома', row.fact.effective_month, row.kind_label, row.amount_display, row.status)
             for row in shown],
            numeric_columns=(3,), expanding_columns=(2, 4),
        )
        for index, row in enumerate(shown):
            key = (row.fact.kind, row.fact.fact_id)
            table.add_menu_command(index, (*key, 'details'), 'Деталі операції',
                                   lambda chosen=row: self.operation_details(chosen))
            if row.reversible:
                table.add_menu_command(index, (*key, 'reverse'), 'Скасувати операцію',
                                       lambda chosen=row: self.reverse(context, chosen), destructive=True)

    # Forms

    def operation_details(self, row: HistoryFactRow) -> Editor:
        editor = self._editor('Деталі операції')
        lines = [f'{row.kind_label} · {row.fact.effective_month} · {row.amount_display}']
        if day := _fact_date(row):
            lines.append(f'Дата операції: {day}')
        if row.explanation:
            lines.append(row.explanation)
        if row.fact.reason:
            lines.append(f'Причина: {row.fact.reason}')
        if reversal := row.fact.reversal:
            lines.append(f'Причина скасування: {reversal.reason}')
        for line in lines:
            editor.body.add_text(line)
        return editor

    def reverse(self, context: HouseholdContext, row: HistoryFactRow) -> Editor:
        fact = row.fact
        form = self.workflows.history_reversal_form(context, fact.account_id, fact.kind, fact.fact_id)
        editor = self._editor('Скасувати операцію')
        editor.body.add_text(f'{row.kind_label} · {fact.effective_month} · {row.amount_display}')
        field_key = ('payment_cancellation.reason' if fact.kind == 'payment'
                     else 'balance_adjustment.cancellation_reason')
        editor.entry('reason', 'Причина скасування', field_key=field_key)
        editor.action('Скасувати операцію', lambda: self.workflows.submit_financial(
            form.submission(required_reason(editor.text('reason'), field_key))), role='danger')
        return editor

    def payment(self, context: HouseholdContext, account_id: str) -> Editor:
        self.workflows.validate_context(context)
        today = kyiv_clock().date()
        form = self.workflows.financial_form(today.strftime('%Y-%m'), account_id=account_id)
        editor = self._editor('Записати платіж')
        amount_key, date_key, month_key = 'payment.custom_amount', 'payment.paid_date', 'payment.period'
        editor.entry('amount', 'Сума, грн', field_key=amount_key)
        editor.entry('date', 'Дата платежу РРРР-ММ-ДД', today.isoformat(), field_key=date_key)
        editor.entry('month', 'Розрахунковий період РРРР-ММ', form.month, field_key=month_key)

        def submit() -> None:
            amount = parse_decimal(editor.text('amount'), amount_key, 'Сума')
            if amount is None or amount <= 0:
                raise _invalid(amount_key, 'Введіть додатну суму платежу')
            paid_date = editor.text('date')
            try:
                if date.fromisoformat(paid_date).isoformat() != paid_date:
                    raise ValueError
            except ValueError as error:
                raise _invalid(date_key, 'Введіть дату платежу у форматі РРРР-ММ-ДД') from error
            try:
                month = validate_month(editor.text('month'))
            except HouseholdError as error:
                raise _invalid(month_key, 'Введіть розрахунковий період у форматі РРРР-ММ') from error
            self.workflows.submit_financial(SubmitHouseholdFinancial(
                replace(form, month=month), 'payment', amount, paid_date=paid_date,
            ))

        editor.action('Записати платіж', submit)
        return editor

    def adjustment(self, context: HouseholdContext, account_id: str) -> Editor:
        self.workflows.validate_context(context)
        form = self.workflows.balance_adjustment_form(account_id)
        editor = self._editor('Скоригувати баланс')
        editor.choice('direction', 'Напрям', [
            (BalanceAdjustmentKind.CREDIT.value, 'На користь оселі'),
            (BalanceAdjustmentKind.DEBT.value, 'На користь постачальника'),
        ])
        editor.entry('amount', 'Сума, грн', field_key='balance_adjustment.amount')
        editor.entry('month', 'Розрахунковий період РРРР-ММ', form.effective_period,
                     field_key='balance_adjustment.period')
        editor.entry('reason', 'Причина коригування', field_key='balance_adjustment.reason')
        editor.action('Зберегти коригування', lambda: self.workflows.submit_balance_adjustment(
            form.submission(editor.key('direction'), editor.text('amount'), editor.text('reason'),
                            editor.text('month')),
        ))
        return editor

    def correct(self, context: HouseholdContext, account_id: str) -> Editor:
        form = self.workflows.account_correction_form(context, account_id)
        editor = self._editor('Редагувати реквізити')
        editor.entry('title', 'Назва рахунку', form.account.title)
        if form.supplier_account:
            editor.entry('number', 'Номер рахунку', form.supplier_account.account_number)
        editor.action('Зберегти реквізити', lambda: self.workflows.submit_account_correction(
            form, title=editor.text('title'),
            account_number=editor.text('number') if form.supplier_account else None,
        ))
        return editor
