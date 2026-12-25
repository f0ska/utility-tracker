"""Physical meter cards and retained lifecycle forms."""
# pyright: reportMissingImports=false
from datetime import date
from decimal import Decimal, InvalidOperation

from gi.repository import Gtk

from application.desktop.household_workflow import kyiv_clock
from application.household_storage import MeterMetadata
from core.metering import ChannelValue
from gtk_ui.controls import OverflowMenu, label
from gtk_ui.form_style import (
    card_header,
    component_count_spinner,
    content_card,
    details_table,
    entry_row,
    field_row,
    section,
)
from presentation.household_display import distinct_labels
from presentation.navigation import has_selected_household

from .meter_labels import installation_labels
from .page import HouseholdPage, clear

HISTORY_ZONES_PER_TABLE = 6
READING_KINDS = {'opening': 'Початкові', 'monthly': 'Місячні', 'final': 'Кінцеві'}


def meter_title(item):
    name = item.metadata.name
    return 'Лічильник' if not name or (name == item.snapshot.stream.stream_id and item.revision == 0) else name


def physical_date(editor, key):
    raw = editor.text(key).strip()
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError as error:
        raise ValueError('Вкажіть дату у форматі РРРР-ММ-ДД.') from error


def reading(editor, key):
    try:
        return Decimal(editor.text(key).strip())
    except InvalidOperation as error:
        raise ValueError('Вкажіть числові показники для всіх зон.') from error


class GtkHouseholdMeters(HouseholdPage):
    def __init__(self, workflows, on_success, *, open_final_period=None):
        super().__init__(workflows, on_success)
        self.open_final_period = open_final_period
        self.selected_tab = 0
        self.tabs = None

    def refresh(self):
        self.tabs = None
        self.start('Лічильники оселі')
        if not has_selected_household(self.workflows):
            self.content.append(label('Оберіть оселю'))
            return
        context = self.workflows.context
        installations = self.workflows.meter_installations(context)
        self.add('named', 'Додати лічильник', lambda: self.new_meter(context), style='btn-primary')
        tabs = Gtk.Notebook()
        tabs.set_show_border(False)
        tabs.add_css_class('meter-notebook')
        self.tabs = tabs
        self.box.append(tabs)
        for installed, title in ((True, 'Встановлені'), (False, 'Зняті')):
            panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
            panel.set_margin_top(24)
            cards = [item for item in installations if item.installed == installed]
            titles = distinct_labels([(item.installation_id, meter_title(item)) for item in cards])
            for item in cards:
                panel.append(self.meter_card(context, item, titles[item.installation_id]))
            if not cards:
                panel.append(label('Встановлених лічильників немає' if installed else 'Знятих лічильників немає'))
            tabs.append_page(panel, Gtk.Label(label=title))
        tabs.set_current_page(self.selected_tab)
        tabs.connect('switch-page', self.keep_tab)

    def keep_tab(self, tabs, _page, index):
        if tabs is self.tabs:
            self.selected_tab = index

    def meter_card(self, context, item, title):
        identity = item.installation_id
        card = content_card()
        header = card_header(title)
        menu = OverflowMenu(card=True)
        header.append(menu)
        card.append(header)
        self.add((identity, 'history'), 'Історія показників', lambda: self.history(item, title), menu=menu)
        self.add((identity, 'edit'), 'Редагувати', lambda: self.edit_meter(context, item, title), menu=menu)
        if item.installed:
            if all(episode.closing is not None for episode in item.snapshot.episodes
                   if episode.episode_id in item.episode_ids):
                self.add((identity, 'opening'), 'Внести початкові показники',
                         lambda: self.opening(context, item, title), menu=menu)
            self.add((identity, 'remove'), 'Зняти лічильник', lambda: self.remove_meter(context, item, title),
                     menu=menu, style='btn-danger')
        metadata = item.metadata
        if metadata.serial_number:
            card.append(label(f'Серійний номер: {metadata.serial_number}'))
        for date_label, value in (('Встановлено', metadata.installed_on), ('Знято', metadata.removed_on)):
            if value:
                card.append(label(f'{date_label}: {value:%d.%m.%Y}'))
        if item.history:
            latest = item.history[0]
            values = {value.channel_id: value.value for value in latest.values}
            card.append(label(f'Показники за {latest.month}'))
            for channel_id, caption in installation_labels(item).items():
                card.append(label(f'{caption}: {values.get(channel_id, "—")}'))
        self.content = card
        for pending in item.pending_finals:
            if pending.actionable and pending.service_id and self.open_final_period is not None:
                self.add((identity, 'final-readings', pending), f'Відкрити показники за {pending.month}',
                         lambda target=pending: self.navigate_final(context, identity, target))
        return card

    def navigate_final(self, context, identity, pending):
        def revalidate():
            fresh = self.workflows.meter_installations(context)
            if not any(item.installation_id == identity and pending in item.pending_finals for item in fresh):
                raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')

        revalidate()
        self.open_final_period(context, pending, revalidate)

    def history(self, item, title):
        editor = self.editor(f'Історія показників · {title}')
        captions = installation_labels(item)
        headings = tuple(captions.values())
        rows = []
        for record in item.history:
            values = {value.channel_id: value.value for value in record.values}
            rows.append((record.month, READING_KINDS[record.kind],
                         *(str(values.get(channel_id, '—')) for channel_id in captions)))
        for start in range(0, len(headings), HISTORY_ZONES_PER_TABLE):
            zone_headings = headings[start:start + HISTORY_ZONES_PER_TABLE]
            first_column = start + 2
            end_column = first_column + len(zone_headings)
            editor.box.append(details_table(
                ('Місяць', 'Показники', *zone_headings),
                [(*row[:2], *row[first_column:end_column]) for row in rows],
                numeric_columns=tuple(range(2, len(zone_headings) + 2)),
                expanding_columns=(1,),
            ))
        return editor

    def new_meter(self, context, *, parent=None, month=None, catalog_service_id=None, on_success=None):
        self.workflows.validate_context(context)
        editor = self.editor('Додати лічильник')
        if parent is not None:
            editor.window.set_transient_for(parent)
            editor.on_success = on_success
        editor.entry('name', 'Назва лічильника')
        editor.entry('serial', 'Серійний номер (необов’язково)')
        services = distinct_labels([
            (service.catalog_service_id, service.title)
            for service in self.workflows.list_catalog_services() if not service.archived
        ])
        editor.choice('service', 'Послуга', list(services.items()), catalog_service_id)
        if not services:
            editor.box.append(label('Додайте активну послугу в каталозі, щоб встановити лічильник.'))
        count = component_count_spinner()
        field_row(editor.box, 'Кількість зон', count)
        editor.entry('installed', 'Дата встановлення РРРР-ММ-ДД (необов’язково)')
        editor.entry('month', 'Місяць початку обліку РРРР-ММ', month or kyiv_clock().strftime('%Y-%m'))
        zones = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        editor.box.append(zones)
        draft = {}

        def refresh_zones(*_args):
            for key in tuple(editor.entries):
                if isinstance(key, tuple):
                    draft[key] = editor.entries.pop(key).get_text()
            clear(zones)
            group = section()
            zones.append(group)
            size = count.get_value_as_int()
            # Allow another batch of zones without allocating an unbounded pasted count.
            adjustment = count.get_adjustment()
            adjustment.set_upper(max(adjustment.get_upper(), size + 10))
            for index in range(size):
                key = ('value', index)
                editor.entries[key] = entry_row(group, f'Початковий показник зони {index + 1}', draft.get(key, ''))

        def save():
            self.workflows.validate_context(context)
            size = count.get_value_as_int()
            metadata = MeterMetadata(editor.text('name').strip(), editor.text('serial').strip(),
                                     (),
                                     physical_date(editor, 'installed'))
            self.workflows.add_meter_installation(
                context, editor.text('month').strip(), editor.key('service'), size, metadata,
                tuple(reading(editor, ('value', i)) for i in range(size)),
            )
            self.selected_tab = 0

        count.connect('value-changed', refresh_zones)
        refresh_zones()
        editor.action('Додати лічильник', save).set_sensitive(bool(services))
        return editor

    def edit_meter(self, context, item, title):
        self.workflows.validate_context(context)
        editor = self.editor('Редагувати лічильник')
        if title != meter_title(item):
            editor.box.append(label(title))
        data = item.metadata
        editor.entry('name', 'Назва лічильника', meter_title(item))
        editor.entry('serial', 'Серійний номер (необов’язково)', data.serial_number)
        editor.entry('installed', 'Дата встановлення РРРР-ММ-ДД (необов’язково)', data.installed_on or '')
        if not item.installed:
            editor.entry('removed', 'Дата зняття РРРР-ММ-ДД (необов’язково)', data.removed_on or '')
        def save():
            metadata = MeterMetadata(editor.text('name').strip(), editor.text('serial').strip(),
                                     data.zone_names,
                                     physical_date(editor, 'installed'),
                                     None if item.installed else physical_date(editor, 'removed'))
            self.workflows.edit_meter_installation(context, item, metadata)

        editor.action('Зберегти', save)
        return editor

    def remove_meter(self, context, item, title):
        self.workflows.validate_context(context)
        editor = self.editor('Зняти лічильник')
        editor.box.append(label(title))
        editor.entry('month', 'Місяць завершення обліку РРРР-ММ', kyiv_clock().strftime('%Y-%m'))
        editor.entry('removed', 'Дата зняття РРРР-ММ-ДД (необов’язково)')
        self.reading_fields(editor, item, 'Кінцевий показник')

        def save():
            values = tuple(reading(editor, c.channel_id) for c in item.snapshot.stream.channels)
            self.workflows.remove_meter_installation(context, item, editor.text('month').strip(), values,
                                                     physical_date(editor, 'removed'))
            self.selected_tab = 1

        editor.action('Зняти лічильник', save, style='btn-danger')
        return editor

    @staticmethod
    def reading_fields(editor, item, title):
        for channel_id, caption in installation_labels(item).items():
            editor.entry(channel_id, f'{title} · {caption}')

    def opening(self, context, item, title):
        if item not in self.workflows.meter_installations(context):
            raise ValueError('Лічильник змінився. Відкрийте форму знову.')
        form = self.workflows.meter_form(item.snapshot.stream.stream_id, 'install')
        editor = self.editor('Внести початкові показники')
        editor.box.append(label(title))
        editor.box.append(label(f'Місяць операції: {form.preparation.operation_month}'))
        self.reading_fields(editor, item, 'Початковий показник')

        def save():
            values = tuple(ChannelValue(c.channel_id, reading(editor, c.channel_id))
                           for c in item.snapshot.stream.channels)
            self.workflows.submit_meter(form, values)

        editor.action('Зберегти', save)
        return editor
