"""Dated final-reading form for a retained resource or agreement."""
from calendar import monthrange
from collections.abc import Callable
from datetime import date

from application.desktop.household_contract import HouseholdTerminalForm
from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdContext, PendingFinalReading
from presentation.views import Editor

from .account_labels import account_labels
from .readings import EndpointKey, endpoint_fields, endpoint_readings, physical_date


def terminal_editor(
    workflows: DesktopWorkflows, open_editor: Callable[[str], Editor], context: HouseholdContext, service_id: str, *,
    pending: PendingFinalReading | None = None, initial_date: date | None = None,
    revalidate: Callable[[], object] | None = None,
) -> Editor:
    workflows.validate_context(context)
    resource_stop = pending is None or pending.resource_stop
    if pending is not None:
        if pending.service_id != service_id or not pending.actionable:
            raise ValueError('Стан обліку змінився. Відкрийте дію знову.')
        initial_date = pending.closure_date or _month_end(pending.month)
    editor = open_editor('Припинити споживання ресурсу' if pending is None else 'Кінцеві показники')
    editor.entry('closure_date', 'Дата завершення РРРР-ММ-ДД', initial_date or '',
                 read_only=pending is not None and pending.closure_date is not None)
    affected = editor.body.add_section()
    fields = editor.body.add_section()
    approved: HouseholdTerminalForm | None = None
    keys: tuple[EndpointKey, ...] = ()
    draft: dict[EndpointKey, str] = {}

    def validate() -> None:
        workflows.validate_context(context)
        if revalidate is not None:
            revalidate()

    def invalidate() -> None:
        nonlocal approved, keys
        approved = None
        for key in keys:
            draft[key] = editor.take(key)
        keys = ()
        affected.clear()
        fields.clear()
        confirm.set_enabled(False)

    def preview() -> None:
        nonlocal approved, keys
        invalidate()
        validate()
        closure = physical_date(editor, 'closure_date')
        if closure is None or (pending and closure.isoformat()[:7] != pending.month):
            raise ValueError('Вкажіть дату завершення в місяці кінцевих показників.')
        form = workflows.terminal_form(service_id, closure, resource_stop=resource_stop)
        preparation = form.preparation
        accounts = account_labels(workflows, workflows.list_accounts())
        for service, account, resumptions in preparation.services:
            description = f'{service.title} · {accounts.get(account) or "Платіжний рахунок"}'
            if resumptions:
                description += f'. Заплановане відновлення збережеться: {", ".join(resumptions)}.'
            affected.add_text(description)
        affected.add_text('Заборгованість залишиться на відповідних рахунках.')
        if not preparation.actionable:
            if not resource_stop or pending:
                raise ValueError('Кінцеві показники недоступні для цієї дати.')
            fields.add_text('Кінцеві показники можна буде внести після настання дати припинення.')
        else:
            keys = endpoint_fields(
                editor, fields.add_section('Кінцеві показники'), workflows, context, preparation, draft,
            )
            if not keys:
                fields.add_text('Усі потрібні показники вже збережені.')
        approved = form
        confirm.set_caption('Запланувати припинення' if not preparation.actionable else 'Підтвердити завершення')
        confirm.set_enabled(True)

    def submit() -> None:
        validate()
        if approved is None or approved.preparation.closure_date != physical_date(editor, 'closure_date'):
            raise ValueError('Перевірте дату завершення обліку.')
        workflows.submit_terminal(approved, endpoint_readings(editor, keys))

    editor.action('Перевірити', preview, close=False)
    confirm = editor.action('Підтвердити завершення', submit)
    confirm.set_enabled(False)
    editor.watch('closure_date', invalidate)
    return editor


def _month_end(month: str) -> date:
    year, number = map(int, month.split('-'))
    return date(year, number, monthrange(year, number)[1])
