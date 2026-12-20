"""Household account setup and the account ledger page."""
# pyright: reportMissingImports=false
from dataclasses import replace
from datetime import date

from gi.repository import Gtk

from application.desktop.contract import (
    BalanceAdjustmentKind,
    FieldProblem,
    SubmitHouseholdFinancial,
    ValidationError,
)
from application.desktop.household_workflow import kyiv_clock
from application.desktop.support import parse_decimal
from core.households import HouseholdError, validate_month
from gtk_ui.controls import KeyDropDown, OverflowMenu, button, label
from gtk_ui.form_style import (
    actions,
    card_header,
    choice_row,
    content_card,
    details_table,
    section,
)
from presentation.household_display import distinct_labels

from .page import HouseholdPage, clear


def supplier_account_labels(workflows):
    providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
    return distinct_labels([
        (link.supplier_account_id, f'{providers[link.supplier_id]} · № {link.account_number}')
        for link in workflows.list_supplier_accounts()
    ])


def account_labels(workflows, accounts):
    providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
    links = {link.supplier_account_id: link for link in workflows.list_supplier_accounts()}
    captions = []
    for account in accounts:
        link = links.get(account.supplier_account_id)
        identity = (f'{account.title} · {providers[link.supplier_id]} · № {link.account_number}'
                    if link else f'{account.title} · Без постачальника')
        captions.append((account.account_id, identity))
    return distinct_labels(captions)


def balance_label(settlement):
    balance = settlement.balance
    if balance == 0:
        return 'Баланс 0,00 грн'
    return f'{"Переплата" if balance > 0 else "Борг"} {abs(balance):.2f} грн'


def required_reason(text, field_key):
    reason = text.strip()
    if not reason:
        raise ValidationError('Вкажіть причину скасування', (FieldProblem(field_key, 'Обов’язкове поле'),))
    return reason


class GtkHouseholdAccounts(HouseholdPage):
    footer_close = False

    def __init__(self, workflows, on_success, back):
        super().__init__(workflows, on_success)
        self.back = back
        self.context = None
        self.account_id = None
        self.parent_title = None
        self.filters_expanded = False
        self.operation = ''
        self.period = ''
        self.start('')

    def show(self, context, account_id, *, parent_title=None):
        self.workflows.validate_context(context)
        self.context = context
        self.account_id = account_id
        self.parent_title = parent_title
        self.filters_expanded = False
        self.operation = self.period = ''
        self.refresh()

    def refresh(self):
        if self.context is None or self.context != self.workflows.context:
            self.account_id = None
            self.start('')
            return
        if all(account.account_id != self.account_id for account in self.workflows.list_accounts()):
            self.start('Рахунок недоступний', parent_title=self.parent_title)
            self.add('back', '← Назад', self.back)
            return
        context, account_id = self.context, self.account_id
        correction = self.workflows.account_correction_form(context, account_id)
        self.start(correction.account.title, parent_title=self.parent_title)
        self.add('back', '← Назад', self.back)
        menu = OverflowMenu()
        self._header_commands.append(menu)
        self.add('correct', 'Редагувати реквізити',
                 lambda: self.correct(context, account_id), menu=menu)
        summary = content_card()
        self.box.append(summary)
        if link := correction.supplier_account:
            providers = distinct_labels([(p.supplier_id, p.name) for p in self.workflows.list_suppliers()])
            summary.append(card_header(providers[link.supplier_id]))
            summary.append(label(f'Номер рахунку: {link.account_number}'))
        balance = label(balance_label(self.workflows.account_settlement(account_id)))
        balance.add_css_class('settings-section-title')
        summary.append(balance)
        related = {}
        for use in correction.active_uses:
            related.setdefault(use.service.service_id, set()).add(use.role)
        if sum('payment' in roles for roles in related.values()) > 1:
            summary.append(label('Спільний рахунок'))
        commands = actions()
        commands.set_margin_top(0)
        summary.append(commands)
        self.controls['payment'] = button(
            commands, 'Записати платіж', lambda: self.invoke(lambda: self.payment(context, account_id)),
            'btn-primary',
        )
        self.controls['adjustment'] = button(
            commands, 'Скоригувати баланс', lambda: self.invoke(lambda: self.adjustment(context, account_id)),
        )
        if related:
            services = distinct_labels([(s.service_id, s.title) for s in self.workflows.list_services()])
            roles = {'payment': 'Оплата', 'submission': 'Подання показників'}
            self.box.append(card_header('Пов’язані послуги'))
            self.box.append(details_table(
                ('Послуга', 'Призначення рахунку'),
                ((services[service_id], ' · '.join(roles[role] for role in roles if role in uses))
                 for service_id, uses in related.items()),
                expanding_columns=(0, 1),
            ))
        rows = [row for period in self.workflows.history().periods for row in period.facts
                if not row.is_reversal and row.fact.account_id == account_id]
        rows.sort(key=lambda row: (self.fact_date(row) or '', row.fact.created_at,
                                   row.fact.effective_month, row.fact.kind, row.fact.fact_id),
                  reverse=True)
        history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.box.append(history)
        history.append(card_header('Історія операцій'))
        expander = Gtk.Expander()
        expander.set_expanded(self.filters_expanded)
        expander.connect('notify::expanded', self._remember_filter_visibility)
        history.append(expander)
        filters = section()
        expander.set_child(filters)
        operation = KeyDropDown()
        operation.replace_choices([('', 'Усі операції'), ('payment', 'Платежі'),
                                   ('adjustment', 'Коригування')], self.operation)
        choice_row(filters, 'Операція', operation)
        period = KeyDropDown()
        months = sorted({row.fact.effective_month for row in rows}, reverse=True)
        if self.period not in months:
            self.period = ''
        period.replace_choices([('', 'Усі періоди'), *((month, month) for month in months)], self.period)
        choice_row(filters, 'Розрахунковий період', period)
        self.operation_filter, self.period_filter = operation, period
        table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        history.append(table)

        def render(*_args):
            self.operation = operation.get_selected_key() or ''
            self.period = period.get_selected_key() or ''
            expander.set_label('Фільтри · Активні' if self.operation or self.period else 'Фільтри')
            clear(table)
            for key in tuple(self.controls):
                if isinstance(key, tuple):
                    del self.controls[key]
            selected = [row for row in rows if (not self.operation or self.operation == row.fact.kind)
                        and (not self.period or self.period == row.fact.effective_month)]
            if selected:
                table.append(self.ledger_table(context, selected))
            else:
                table.append(label('За цими фільтрами операцій немає' if rows else 'Операцій ще немає'))

        operation.connect('notify::selected', render)
        period.connect('notify::selected', render)
        render()

    def _remember_filter_visibility(self, expander, _property):
        self.filters_expanded = expander.get_expanded()

    @staticmethod
    def fact_date(row):
        return row.fact.paid_date if row.fact.kind == 'payment' else row.fact.created_at[:10]

    def ledger_table(self, context, rows):
        grid = details_table(
            ('Дата', 'Період', 'Операція', 'Сума, грн', 'Стан', 'Дії'),
            ((self.fact_date(row) or 'Невідома', row.fact.effective_month,
              row.kind_label, row.amount_display, row.status) for row in rows),
            numeric_columns=(3,), expanding_columns=(2, 4),
        )
        for index, row in enumerate(rows, 1):
            fact = row.fact
            menu = OverflowMenu()
            grid.attach(menu, 5, index, 1, 1)
            self.add((fact.kind, fact.fact_id, 'details'), 'Деталі операції',
                     lambda r=row: self.operation_details(r), menu=menu)
            if row.reversible:
                self.add((fact.kind, fact.fact_id, 'reverse'), 'Скасувати операцію',
                         lambda r=row: self.reverse(context, r), style='btn-danger', menu=menu)
        return grid

    def operation_details(self, row):
        editor = self.editor('Деталі операції')
        editor.box.append(label(f'{row.kind_label} · {row.fact.effective_month} · {row.amount_display}'))
        date = self.fact_date(row)
        if date:
            editor.box.append(label(f'Дата операції: {date}'))
        if row.explanation:
            editor.box.append(label(row.explanation))
        if row.fact.reason:
            editor.box.append(label(f'Причина: {row.fact.reason}'))
        if reversal := row.fact.reversal:
            editor.box.append(label(f'Причина скасування: {reversal.reason}'))
        return editor

    def reverse(self, context, row):
        fact = row.fact
        form = self.workflows.history_reversal_form(context, fact.account_id, fact.kind, fact.fact_id)
        editor = self.editor('Скасувати операцію')
        editor.box.append(label(f'{row.kind_label} · {fact.effective_month} · {row.amount_display}'))
        reason_key = ('payment_cancellation.reason' if fact.kind == 'payment'
                      else 'balance_adjustment.cancellation_reason')
        editor.entry('reason', 'Причина скасування', field_key=reason_key)
        editor.action('Скасувати операцію',
                      lambda: self.workflows.submit_financial(form.submission(
                          required_reason(editor.text('reason'), reason_key))),
                      style='btn-danger')
        return editor

    def payment(self, context, account_id):
        self.workflows.validate_context(context)
        today = kyiv_clock().date()
        form = self.workflows.financial_form(today.strftime('%Y-%m'), account_id=account_id)
        editor = self.editor('Записати платіж')
        amount_key = 'payment.custom_amount'
        date_key = 'payment.paid_date'
        month_key = 'payment.period'
        editor.entry('amount', 'Сума, грн', field_key=amount_key)
        editor.entry('date', 'Дата платежу РРРР-ММ-ДД', today.isoformat(), field_key=date_key)
        editor.entry('month', 'Розрахунковий період РРРР-ММ', form.month, field_key=month_key)

        def submit():
            amount = parse_decimal(editor.text('amount'), amount_key)
            if amount is None or amount <= 0:
                message = 'Введіть додатну суму платежу'
                raise ValidationError(message, (FieldProblem(amount_key, message),))
            paid_date = editor.text('date')
            try:
                if date.fromisoformat(paid_date).isoformat() != paid_date:
                    raise ValueError
            except ValueError as error:
                message = 'Введіть дату платежу у форматі РРРР-ММ-ДД'
                raise ValidationError(message, (FieldProblem(date_key, message),)) from error
            try:
                month = validate_month(editor.text('month'))
            except HouseholdError as error:
                message = 'Введіть розрахунковий період у форматі РРРР-ММ'
                raise ValidationError(message, (FieldProblem(month_key, message),)) from error
            self.workflows.submit_financial(SubmitHouseholdFinancial(
                replace(form, month=month), 'payment', amount, paid_date=paid_date,
            ))

        editor.action('Записати платіж', submit)
        return editor

    def adjustment(self, context, account_id):
        self.workflows.validate_context(context)
        form = self.workflows.balance_adjustment_form(account_id)
        editor = self.editor('Скоригувати баланс')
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

    def correct(self, context, account_id):
        form = self.workflows.account_correction_form(context, account_id)
        editor = self.editor('Редагувати реквізити')
        editor.window.set_default_size(620, -1)
        editor.entry('title', 'Назва рахунку', form.account.title)
        if form.supplier_account:
            editor.entry('number', 'Номер рахунку', form.supplier_account.account_number)
        editor.action('Зберегти реквізити', lambda: self.workflows.submit_account_correction(
            form, title=editor.text('title'),
            account_number=editor.text('number') if form.supplier_account else None,
        ))
        return editor
