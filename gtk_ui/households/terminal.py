"""Dated final-reading form for a retained resource or agreement."""

from calendar import monthrange
from datetime import date

from gi.repository import Gtk

from application.household_storage import HouseholdStreamInput
from core.metering import ChannelValue
from gtk_ui.controls import button, label
from gtk_ui.form_style import section

from .accounts import account_labels
from .meter_labels import installation_labels, tariff_channel_captions
from .meters import meter_title, physical_date, reading
from .page import clear


def terminal_editor(page, context, service_id, *, pending=None, initial_date=None, revalidate=None):
    workflows = page.workflows
    workflows.validate_context(context)
    resource_stop = pending is None or pending.resource_stop
    if pending is not None:
        if pending.service_id != service_id or not pending.actionable:
            raise ValueError('Стан обліку змінився. Відкрийте дію знову.')
        initial_date = pending.closure_date or month_end(pending.month)
    editor = page.editor('Припинити споживання ресурсу' if pending is None else 'Кінцеві показники')
    day = editor.entry('closure_date', 'Дата завершення РРРР-ММ-ДД', initial_date or '')
    if pending is not None and pending.closure_date is not None:
        day.set_editable(False)
    affected = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    editor.box.append(affected)
    editor.box.append(fields)
    approved = None
    keys = ()
    draft = {}

    def validate():
        workflows.validate_context(context)
        if revalidate is not None:
            revalidate()

    def invalidate(*_args):
        nonlocal approved, keys
        approved = None
        for key in keys:
            draft[key] = editor.entries.pop(key).get_text()
        keys = ()
        clear(affected)
        clear(fields)
        confirm.set_sensitive(False)

    def preview():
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
            affected.append(label(description))
        affected.append(label('Заборгованість залишиться на відповідних рахунках.'))
        if not preparation.actionable:
            if not resource_stop or pending:
                raise ValueError('Кінцеві показники недоступні для цієї дати.')
            fields.append(label('Кінцеві показники можна буде внести після настання дати припинення.'))
        else:
            reading_fields = section('Кінцеві показники')
            fields.append(reading_fields)
            keys = endpoint_fields(editor, reading_fields, workflows, context, preparation, draft)
            if not keys:
                fields.append(label('Усі потрібні показники вже збережені.'))
        approved = form
        confirm.set_label('Запланувати припинення' if not preparation.actionable else 'Підтвердити завершення')
        confirm.set_sensitive(True)

    def submit():
        validate()
        if approved is None or approved.preparation.closure_date != physical_date(editor, 'closure_date'):
            raise ValueError('Перевірте дату завершення обліку.')
        workflows.submit_terminal(approved, endpoint_readings(editor, keys))


    if not page.footer_close:
        button(editor.actions, 'Скасувати', editor.window.destroy)
    editor.prepare = editor.action('Перевірити', preview, close=False)
    confirm = editor.action('Підтвердити завершення', submit)
    confirm.set_sensitive(False)
    day.connect('changed', invalidate)
    return editor


def month_end(month):
    year, number = map(int, month.split('-'))
    return date(year, number, monthrange(year, number)[1])


def endpoint_fields(editor, group, workflows, context, preparation, draft):
    installs = {(item.snapshot.stream.stream_id, episode): item
                for item in workflows.meter_installations(context) for episode in item.episode_ids}
    captions = tariff_channel_captions(workflows, (service.service_id for service, _, _ in preparation.services),
                                       preparation.month)
    keys = tuple((stream, endpoint.episode_id, endpoint.channel_id) for stream, endpoint in preparation.endpoints)
    for key in keys:
        stream, episode, channel_id = key
        item = installs[stream, episode]
        caption = captions.get((stream, channel_id)) or installation_labels(item)[channel_id]
        editor.entry(key, f'{meter_title(item)} · {caption}', draft.get(key, ''), group=group)
    return keys


def endpoint_readings(editor, keys):
    return tuple(HouseholdStreamInput(stream, episode, (ChannelValue(channel, reading(editor, key)),))
                 for key in keys for stream, episode, channel in (key,))
