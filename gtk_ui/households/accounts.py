"""Household accounts and settlement."""
# pyright: reportMissingImports=false
from datetime import date
from decimal import Decimal

from application.desktop.contract import SubmitHouseholdFinancial
from gtk_ui.controls import label
from gtk_ui.form_style import (
    section,
)

from .page import HouseholdPage


class GtkHouseholdAccounts(HouseholdPage):
    def refresh(self):
        self.start('Рахунки оселі, включно з попередніми')
        self.add('supplier', 'Новий постачальник', self.supplier)
        self.add('supplier_account', 'Новий особовий рахунок', self.supplier_account)
        self.add('account', 'Новий фінансовий рахунок', self.account)
        for account in self.workflows.list_accounts():
            settlement = self.workflows.account_settlement(account.account_id)
            self.content = section(account.title, card=True)
            self.box.append(self.content)
            self.content.append(label(f'Баланс: {settlement.balance}'))
            self.add(account.account_id, 'Платежі та коригування', lambda a=account: self.finance(a.account_id))

    def supplier(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити', lambda: self.workflows.create_supplier(context, editor.text('name')))
        return editor

    def supplier_account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Особовий рахунок постачальника')
        editor.choice('supplier', 'Постачальник', [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.entry('number', 'Номер')
        editor.action('Створити', lambda: self.workflows.create_supplier_account(context, editor.key('supplier'), editor.text('number')))
        return editor

    def account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Фінансовий рахунок')
        editor.entry('title', 'Назва')
        editor.choice('supplier_account', 'Особовий рахунок', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()])
        editor.action('Створити', lambda: self.workflows.create_account(context, editor.text('title'), editor.key('supplier_account') or None))
        return editor

    def finance(self, account_id):
        editor = self.editor('Платежі попереднього / поточного рахунку')
        context = self.workflows.context
        assert context is not None
        editor.entry('month', 'Місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.financial_form(editor.text('month'), account_id=account_id)
            editor.entry('amount', 'Сума')
            editor.entry('date', 'Дата платежу РРРР-ММ-ДД', date.today().isoformat())
            editor.entry('reason', 'Причина коригування / скасування')
            editor.action('Оплатити рахунок', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(editor.text('amount')), paid_date=editor.text('date'))))
            editor.action('Скоригувати баланс (знак суми визначає напрям)', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal(editor.text('amount')), reason=editor.text('reason'))))
            for action, facts in (('reverse_payment', self.workflows.account_payments(context, account_id)), ('reverse_adjustment', self.workflows.account_adjustments(context, account_id))):
                for fact in facts:
                    editor.box.append(label(f'{fact.month}: {fact.amount} · {fact.fact_id} · {fact.reason or ""}'))
                    editor.action(f'Скасувати {fact.fact_id}', lambda f=fact, a=action: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'reverse_payment' if a == 'reverse_payment' else 'reverse_adjustment', fact_id=f.fact_id, reason=editor.text('reason'))), style='btn-danger')
        editor.action('Завантажити історію та форму', load, close=False)
        return editor
