"""Household tariff plans."""
from datetime import date
from decimal import Decimal

from application.desktop.household_contract import SharedRateEdit
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import (
    tariff_schedule,
)

from .page import HouseholdPage, label


class QtHouseholdTariffs(HouseholdPage):
    def refresh(self):
        self.start('Спільні тарифні плани')
        self.add('new', 'Новий план', self.new)
        for plan in self.workflows.list_plans():
            if not plan.structure_signature.startswith('{'):
                continue
            self.box.addWidget(label(f'{plan.name} · {plan.plan_id}'))
            self.box.addWidget(label(tariff_schedule(plan)))
            self.add(plan.plan_id, 'Редагувати / копіювати', lambda p=plan: self.edit(p.plan_id))

    def new(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Новий тарифний план')
        editor.choice('preset', 'Тип послуги', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('name', 'Назва')
        editor.choice('supplier', 'Постачальник', [('', 'Не задано')] + [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.action('Створити', lambda: self.workflows.create_plan(context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None))
        return editor

    def edit(self, plan_id):
        form = self.workflows.plan_form(plan_id)
        editor = self.editor(form.plan.name)
        editor.entry('name', 'Назва копії', form.plan.name + ' (копія)')
        editor.action('Копіювати план', lambda: self.workflows.copy_plan(form, editor.text('name')))
        editor.entry('effective_date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        for component in form.plan.components:
            editor.box.addWidget(label(component.title + ': ' + '; '.join(f'{r.effective_from}: {r.value}' for r in component.rates)))
            editor.entry(component.key, f'Нова ставка: {component.title}')
        def preview():
            edits = tuple(SharedRateEdit(c.key, editor.text('effective_date'), Decimal(editor.text(c.key)) if editor.text(c.key) else None) for c in form.plan.components)
            result = self.workflows.preview_plan(form, edits)
            editor.box.addWidget(label(f'Поточний місяць: {result.trusted_month}'))
            for attached in result.attached:
                editor.box.addWidget(label(' · '.join(attached)))
            editor.box.addWidget(label('Нарахування для явної корекції:'))
            for eligible in result.eligible:
                editor.box.addWidget(label(' · '.join(eligible)))
            editor.action('Лише зберегти ставки', lambda: self.workflows.confirm_plan(result, False))
            editor.action('Скоригувати всі показані нарахування', lambda: self.workflows.confirm_plan(result, True))
            editor.action('Скасувати попередній перегляд', lambda: self.workflows.cancel_plan(result))
        editor.action('Попередній перегляд', preview, close=False)
        return editor
