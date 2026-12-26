"""The form of a catalogue service and of the providers that offer it."""
from collections.abc import Callable
from dataclasses import replace
from uuid import uuid4

from application.catalogue_storage import CatalogServiceCommand
from application.desktop.interfaces import DesktopCatalogueScreenWorkflows
from core.service_catalogue import CatalogService
from presentation.household_display import distinct_labels
from presentation.views import Editor

from .feedback import save_action
from .providers import add_locked_provider


def service_editor(
    workflows: DesktopCatalogueScreenWorkflows, new_editor: Callable[[str], Editor],
    service: CatalogService | None = None, *, locked_provider_id: str | None = None,
) -> Editor:
    """Create a service or edit one; a locked provider always offers the new service."""
    editor = new_editor('Редагувати послугу' if service else 'Нова послуга')
    editor.entry('title', 'Назва послуги', service.title if service else '')
    membership = {
        record.provider_id: record.active
        for record in workflows.list_provider_services(catalog_service_id=service.catalog_service_id)
    } if service else {}
    names = distinct_labels([(provider.supplier_id, provider.name) for provider in workflows.list_suppliers()])
    providers = editor.add_section('Постачальники')
    if locked_provider_id is not None:
        add_locked_provider(editor, providers, locked_provider_id, names)
    options = providers.add_section(rhythm='options')
    existing: list[str] = []
    drafts: list[str] = []

    def update_save() -> None:
        selected = locked_provider_id in names or any(
            editor.checked(('provider', provider_id)) for provider_id in existing
        ) or any(editor.checked(('draft', index)) for index in range(len(drafts)))
        available = locked_provider_id is None or locked_provider_id in names
        save.set_enabled(available and bool(editor.text('title').strip()) and (service is not None or selected))

    def add_draft() -> None:
        name = editor.text('new_provider').strip()
        if not name:
            return
        key = ('draft', len(drafts))
        editor.option(key, f'{name} · новий', True, area=options)
        drafts.append(name)
        editor.watch(key, update_save)
        editor.set_text('new_provider', '')
        add.set_enabled(False)
        update_save()

    for provider_id, name in sorted(names.items(), key=lambda item: item[1].casefold()):
        if provider_id == locked_provider_id:
            continue
        if provider_id in membership:
            options.add_text(f'{name} · {"підключено" if membership[provider_id] else "вимкнено"}')
        else:
            editor.option(('provider', provider_id), name, area=options)
            existing.append(provider_id)
            editor.watch(('provider', provider_id), update_save)
    editor.entry('new_provider', 'Назва нового постачальника', area=providers)
    add = providers.add_command('Додати', add_draft)
    add.set_enabled(False)
    editor.watch('new_provider', lambda: add.set_enabled(bool(editor.text('new_provider').strip())))
    editor.on_enter('new_provider', add_draft)
    identity = service.catalog_service_id if service else uuid4().hex

    def submit() -> None:
        title = editor.text('title').strip()
        record = replace(service, title=title) if service else CatalogService(identity, title)
        chosen = tuple(provider_id for provider_id in existing if editor.checked(('provider', provider_id)))
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(record, service.revision if service else None),
            chosen if locked_provider_id is None else (locked_provider_id, *chosen),
            tuple(name for index, name in enumerate(drafts) if editor.checked(('draft', index))),
        )

    save = save_action(editor, 'Зберегти зміни' if service else 'Створити послугу', submit)
    editor.watch('title', update_save)
    update_save()
    return editor
