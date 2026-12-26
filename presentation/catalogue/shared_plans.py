"""Forms of the tariff plans that households share: a new plan, a copy and corrected rates."""
from collections.abc import Callable
from datetime import date

from application.desktop.household_contract import SharedPlanPreview, SharedRateEdit
from application.desktop.interfaces import DesktopCatalogueScreenWorkflows
from core.households import HouseholdContext
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import distinct_labels
from presentation.views import Editor

from .feedback import catalogue_call, save_action
from .rates import parse_date, parse_price, shared_rate_rows

NewEditor = Callable[[str], Editor]
RATE_HEADERS = ('Складова', 'Діє з', 'Ставка', 'Одиниця')
RATE_COLUMNS = {'numeric_columns': (2,), 'expanding_columns': (0,)}


def new_plan_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: NewEditor, context: HouseholdContext,
) -> Editor:
    editor = new_editor('Новий тарифний план')
    editor.choice('preset', 'Тип послуги', [(preset.key, preset.title) for preset in BUILT_IN_PRESETS.all()])
    editor.entry('name', 'Назва')
    editor.choice('supplier', 'Постачальник', [
        ('', 'Не задано'), *((provider.supplier_id, provider.name) for provider in workflows.list_suppliers()),
    ])
    save_action(editor, 'Створити', lambda: workflows.create_plan(
        context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None,
    ))
    return editor


def _service_labels(preview: SharedPlanPreview) -> dict[tuple[str, str], str]:
    """Name the services that use the plan; the affected charges belong to the same services."""
    return distinct_labels([((household_id, service_id), f'{household} · {service}')
                            for household_id, service_id, household, service in preview.attached])


def plan_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: NewEditor, plan_id: str, *, today: date,
) -> Editor:
    """Copy a plan, or change its rates after showing what the change affects."""
    form = workflows.plan_form(plan_id)
    editor = new_editor(form.plan.name)
    editor.entry('name', 'Назва копії', f'{form.plan.name} (копія)')
    save_action(editor, 'Копіювати план', lambda: workflows.copy_plan(form, editor.text('name')))
    editor.entry('effective_date', 'Ставки діють з РРРР-ММ-ДД', today.isoformat())
    editor.body.add_heading('Історія ставок')
    editor.body.add_table(RATE_HEADERS, shared_rate_rows(form.plan), **RATE_COLUMNS)
    for component in form.plan.components:
        editor.entry(component.key, f'Нова ставка: {component.title}')

    def preview() -> None:
        day = parse_date(editor.text('effective_date')).isoformat()
        edits = tuple(SharedRateEdit(component.key, day, parse_price(editor.text(component.key)))
                      for component in form.plan.components)
        result = catalogue_call(lambda: workflows.preview_plan(form, edits))
        body = editor.body
        body.add_text(f'Поточний місяць: {result.trusted_month}')
        labels = _service_labels(result)
        for household_id, service_id, _household, _service in result.attached:
            body.add_text(labels[household_id, service_id])
        body.add_text('Нарахування для явної корекції:')
        for household_id, month, service_id in result.eligible:
            body.add_text(f'{labels[household_id, service_id]} · {month}')
        save_action(editor, 'Лише зберегти ставки', lambda: workflows.confirm_plan(result, False))
        save_action(editor, 'Скоригувати всі показані нарахування', lambda: workflows.confirm_plan(result, True))
        save_action(editor, 'Скасувати попередній перегляд', lambda: workflows.cancel_plan(result), role='secondary')

    editor.action('Попередній перегляд', preview, close=False)
    return editor
