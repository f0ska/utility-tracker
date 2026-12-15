"""Retained GTK forms for shared tariff plans and providers."""
from datetime import date
from decimal import Decimal

from application.desktop.household_contract import SharedRateEdit
from application.desktop.interfaces import DesktopCatalogueEditorWorkflows
from core.service_presets import BUILT_IN_PRESETS
from gtk_ui.controls import KeyDropDown, label
from gtk_ui.form_style import choice_row


def locked_provider(group, provider_id, names):
    control = KeyDropDown()
    control.replace_choices([(provider_id, names[provider_id])] if provider_id in names else [])
    control.set_sensitive(False)
    choice_row(group, 'Постачальник', control, 'Цей постачальник більше недоступний.',
               help_text='Постачальника задано карткою, з якої відкрито форму.')
    return control


class CatalogueEditors:
    """Retained GTK forms for preset plans and providers."""

    def __init__(self, workflows: DesktopCatalogueEditorWorkflows, editor):
        self.workflows = workflows
        self.editor = editor

    def new_plan(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Новий тарифний план')
        editor.choice('preset', 'Тип послуги', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('name', 'Назва')
        editor.choice('supplier', 'Постачальник', [('', 'Не задано')] + [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.action('Створити', lambda: self.workflows.create_plan(context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None))
        return editor

    def edit_plan(self, plan_id):
        form = self.workflows.plan_form(plan_id)
        editor = self.editor(form.plan.name)
        editor.entry('name', 'Назва копії', form.plan.name + ' (копія)')
        editor.action('Копіювати план', lambda: self.workflows.copy_plan(form, editor.text('name')))
        editor.entry('effective_date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        for component in form.plan.components:
            editor.box.append(label(component.title + ': ' + '; '.join(f'{r.effective_from}: {r.value}' for r in component.rates)))
            editor.entry(component.key, f'Нова ставка: {component.title}')
        def preview():
            edits = tuple(SharedRateEdit(c.key, editor.text('effective_date'), Decimal(editor.text(c.key)) if editor.text(c.key) else None) for c in form.plan.components)
            result = self.workflows.preview_plan(form, edits)
            editor.box.append(label(f'Поточний місяць: {result.trusted_month}'))
            for attached in result.attached:
                editor.box.append(label(' · '.join(attached)))
            editor.box.append(label('Нарахування для явної корекції:'))
            for eligible in result.eligible:
                editor.box.append(label(' · '.join(eligible)))
            editor.action('Лише зберегти ставки', lambda: self.workflows.confirm_plan(result, False))
            editor.action('Скоригувати всі показані нарахування', lambda: self.workflows.confirm_plan(result, True))
            editor.action('Скасувати попередній перегляд', lambda: self.workflows.cancel_plan(result), style='btn-secondary')
        editor.action('Попередній перегляд', preview, close=False)
        return editor

    def new_provider(self):
        editor = self.editor('Новий постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити постачальника', lambda: self.workflows.create_provider(editor.text('name')))
        return editor
