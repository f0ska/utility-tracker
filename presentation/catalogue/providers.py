"""Provider forms for names, reporting offsets and availability cutoffs."""
from collections.abc import Callable

from application.catalogue_storage import ProviderCutoffPreparation
from application.desktop.interfaces import (
    DesktopCatalogueScreenWorkflows,
    DesktopReportingSettingsWorkflows,
)
from core.households import HouseholdConflictError, validate_month
from core.metering_records import Supplier
from core.service_catalogue import ProviderCutoff
from presentation.settings.screen import REPORTING_OFFSET_HINT
from presentation.views import Editor, FormArea

from .feedback import catalogue_call, save_action

NewEditor = Callable[[str], Editor]


def add_locked_provider(editor: Editor, area: FormArea, provider_id: str, names: dict[str, str]) -> None:
    """Show the provider whose card opened the form; it cannot be changed there."""
    editor.choice(
        'provider', 'Постачальник', [(provider_id, names[provider_id])] if provider_id in names else [], area=area,
        empty='Цей постачальник більше недоступний.',
        hint='Постачальника задано карткою, з якої відкрито форму.',
    )
    editor.set_enabled('provider', False)


def new_provider_editor(workflows: DesktopCatalogueScreenWorkflows, new_editor: NewEditor) -> Editor:
    editor = new_editor('Новий постачальник')
    editor.entry('name', 'Назва')
    save_action(editor, 'Створити постачальника', lambda: workflows.create_provider(editor.text('name')))
    return editor


def rename_provider_editor(workflows: DesktopCatalogueScreenWorkflows, new_editor: NewEditor, provider: Supplier) -> Editor:
    editor = new_editor('Редагувати назву постачальника')
    editor.entry('name', 'Назва', provider.name)
    editor.action('Зберегти назву', lambda: catalogue_call(
        lambda: workflows.rename_provider(provider.supplier_id, provider.name, editor.text('name')),
        conflict='Дані постачальника змінилися. Закрийте й відкрийте форму знову.',
        refused='Вкажіть назву постачальника.',
    ))
    return editor


def provider_reporting_offset_editor(
    workflows: DesktopReportingSettingsWorkflows, new_editor: NewEditor, provider: Supplier,
) -> Editor:
    form = workflows.reporting_offset_form(provider.supplier_id)
    editor = new_editor('Дата відкриття подання показників')
    editor.body.add_text(provider.name)
    editor.choice(
        'reporting_schedule', 'Зміщення постачальника',
        [('inherit', 'Використовувати загальне налаштування'), ('override', 'Власне зміщення')],
        'inherit' if form.days is None else 'override',
        hint=(
            'Зміщення діє для послуг, показання яких приймає ця компанія, '
            'і для її послуг без окремого рахунку подання.'
        ),
    )
    editor.entry(
        'reporting_offset', 'Власне зміщення (дні)', '' if form.days is None else form.days,
        field_key='reporting_offset', hint=REPORTING_OFFSET_HINT,
    )

    def inherited() -> bool:
        return editor.selected('reporting_schedule') == 'inherit'

    def update_field() -> None:
        editor.set_enabled('reporting_offset', not inherited())

    editor.watch('reporting_schedule', update_field)
    update_field()
    editor.action(
        'Зберегти зміщення',
        lambda: workflows.submit_reporting_offset(form, None if inherited() else editor.text('reporting_offset')),
    )
    return editor


def provider_cutoff_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: NewEditor, provider_id: str, provider_name: str,
    service_id: str | None = None, service_name: str | None = None,
) -> Editor:
    """End the work of a provider or one of its services after showing whom it affects."""
    editor = new_editor('Припинити роботу постачальника' if service_id is None else 'Припинити пропозицію')
    editor.body.add_text(provider_name if service_name is None else f'{provider_name} · {service_name}')
    editor.entry('cutoff', 'Перший місяць без послуги (РРРР-ММ)')
    summary = editor.body.add_text('')
    summary.set_visible(False)
    prepared: ProviderCutoffPreparation | None = None

    def invalidate() -> None:
        nonlocal prepared
        prepared = None
        summary.set_visible(False)
        confirm.set_enabled(False)

    def preview() -> None:
        nonlocal prepared
        invalidate()
        month = editor.text('cutoff').strip()
        try:
            validate_month(month)
            cutoff = ProviderCutoff(provider_id, service_id, month)
        except ValueError:
            raise ValueError('Вкажіть перший місяць без послуги у форматі РРРР-ММ.') from None
        prepared = catalogue_call(lambda: workflows.prepare_provider_cutoff(cutoff), conflict=None)
        impact = [f'{item.household_name} · {item.service_title} · з {item.first_affected_month}'
                  for item in prepared.affected]
        summary.set_text('\n'.join([
            f'Перший місяць без послуги: {month}.',
            *(impact or ['Немає підключень, яких стосується ця зміна.']),
        ]))
        summary.set_visible(True)
        confirm.set_enabled(True)

    def commit() -> None:
        if not editor.is_open:
            return
        checked = prepared
        if checked is None or checked.cutoff.cutoff_month != editor.text('cutoff').strip():
            raise ValueError('Перевірте місяць і наслідки припинення.')
        try:
            workflows.commit_provider_cutoff(checked)
        except HouseholdConflictError:
            invalidate()
            raise ValueError('Підключення або дані каталогу змінилися. Повторіть перевірку.') from None

    editor.action('Перевірити', preview, close=False)
    confirm = save_action(editor, 'Підтвердити припинення', commit, role='danger')
    confirm.set_enabled(False)
    editor.watch('cutoff', invalidate)
    return editor
