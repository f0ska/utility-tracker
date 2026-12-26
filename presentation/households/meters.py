"""Physical meter cards and retained lifecycle forms."""
from collections.abc import Callable

from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from application.household_storage import MeterInstallation, MeterMetadata
from core.households import HouseholdContext, PendingFinalReading
from core.metering import ChannelValue
from presentation.household_display import distinct_labels
from presentation.views import Card, Editor, Page

from .meter_labels import installation_labels, meter_title
from .readings import physical_date, reading
from .selection import has_selected_household

HISTORY_ZONES_PER_TABLE = 6
READING_KINDS = {'opening': 'Початкові', 'monthly': 'Місячні', 'final': 'Кінцеві'}
_INSTALLED, _REMOVED = 0, 1


def new_meter_editor(
    workflows: DesktopWorkflows, open_editor: Callable[[str], Editor], context: HouseholdContext, *,
    month: str | None = None, catalog_service_id: str | None = None,
) -> Editor:
    workflows.validate_context(context)
    editor = open_editor('Додати лічильник')
    editor.entry('name', 'Назва лічильника')
    editor.entry('serial', 'Серійний номер (необов’язково)')
    services = distinct_labels([
        (service.catalog_service_id, service.title)
        for service in workflows.list_catalog_services() if not service.archived
    ])
    editor.choice('service', 'Послуга', services.items(), catalog_service_id)
    if not services:
        editor.body.add_text('Додайте активну послугу в каталозі, щоб встановити лічильник.')
    editor.number('zones', 'Кількість зон', lower=1, upper=5)
    editor.entry('installed', 'Дата встановлення РРРР-ММ-ДД (необов’язково)')
    editor.entry('month', 'Місяць початку обліку РРРР-ММ', month or kyiv_clock().strftime('%Y-%m'))
    openings = editor.body.add_section()
    shown = 0
    draft: dict[int, str] = {}

    def refresh_zones() -> None:
        nonlocal shown
        for index in range(shown):
            draft[index] = editor.take(('value', index))
        openings.clear()
        shown = editor.value('zones')
        # Allow another batch of zones without allocating an unbounded pasted count.
        editor.raise_limit('zones', shown + 10)
        for index in range(shown):
            editor.entry(('value', index), f'Початковий показник зони {index + 1}', draft.get(index, ''), area=openings)

    def save() -> None:
        workflows.validate_context(context)
        size = editor.value('zones')
        metadata = MeterMetadata(editor.text('name').strip(), editor.text('serial').strip(), (),
                                 physical_date(editor, 'installed'))
        workflows.add_meter_installation(
            context, editor.text('month').strip(), editor.key('service'), size, metadata,
            tuple(reading(editor, ('value', index)) for index in range(size)),
        )

    editor.watch('zones', refresh_zones)
    refresh_zones()
    editor.action('Додати лічильник', save).set_enabled(bool(services))
    return editor


class HouseholdMetersScreen:
    def __init__(
        self, workflows: DesktopWorkflows, view: Page, on_success: Callable[[], None], *,
        open_final_period: Callable[[HouseholdContext, PendingFinalReading, Callable[[], None]], None],
    ):
        self.workflows = workflows
        self.view = view
        self.on_success = on_success
        self.open_final_period = open_final_period
        self.selected_tab = _INSTALLED

    def refresh(self) -> None:
        view = self.view
        view.start('Лічильники оселі')
        context = self.workflows.context
        if context is None or not has_selected_household(self.workflows):
            view.add_text('Оберіть оселю')
            return
        installations = self.workflows.meter_installations(context)
        view.add_command('named', 'Додати лічильник', lambda: self.new_meter(context), role='primary')
        panels = view.add_tabs(('Встановлені', 'Зняті'), self.selected_tab, self._keep_tab)
        for index, panel in enumerate(panels):
            cards = [item for item in installations if item.installed == (index == _INSTALLED)]
            titles = distinct_labels([(item.installation_id, meter_title(item)) for item in cards])
            for item in cards:
                title = titles[item.installation_id]
                self._fill_card(panel.add_card(title), context, item, title)
            if not cards:
                panel.add_text('Встановлених лічильників немає' if index == _INSTALLED else 'Знятих лічильників немає')

    def changed(self) -> None:
        self.refresh()
        self.on_success()

    def _keep_tab(self, index: int) -> None:
        self.selected_tab = index

    def _editor(self, title: str, *, shown_tab: int | None = None) -> Editor:
        """Open a form; after its success the page shows the given tab."""
        def finished() -> None:
            if shown_tab is not None:
                self.selected_tab = shown_tab
            self.changed()

        return self.view.new_editor(title, finished)

    def _fill_card(self, card: Card, context: HouseholdContext, item: MeterInstallation, title: str) -> None:
        identity = item.installation_id
        card.add_menu_command((identity, 'history'), 'Історія показників', lambda: self.history(item, title))
        card.add_menu_command((identity, 'edit'), 'Редагувати', lambda: self.edit_meter(context, item, title))
        if item.installed:
            if all(episode.closing is not None for episode in item.snapshot.episodes
                   if episode.episode_id in item.episode_ids):
                card.add_menu_command((identity, 'opening'), 'Внести початкові показники',
                                      lambda: self.opening(context, item, title))
            card.add_menu_command((identity, 'remove'), 'Зняти лічильник',
                                  lambda: self.remove_meter(context, item, title), destructive=True)
        metadata = item.metadata
        if metadata.serial_number:
            card.add_text(f'Серійний номер: {metadata.serial_number}')
        for date_label, value in (('Встановлено', metadata.installed_on), ('Знято', metadata.removed_on)):
            if value:
                card.add_text(f'{date_label}: {value:%d.%m.%Y}')
        if item.history:
            latest = item.history[0]
            values = {value.channel_id: value.value for value in latest.values}
            card.add_text(f'Показники за {latest.month}')
            for channel_id, caption in installation_labels(item).items():
                card.add_text(f'{caption}: {values.get(channel_id, "—")}')
        for pending in item.pending_finals:
            if pending.actionable and pending.service_id:
                card.add_command((identity, 'final-readings', pending), f'Відкрити показники за {pending.month}',
                                 lambda target=pending: self._open_final(context, identity, target))

    def _open_final(self, context: HouseholdContext, identity: str, pending: PendingFinalReading) -> None:
        def revalidate() -> None:
            fresh = self.workflows.meter_installations(context)
            if not any(item.installation_id == identity and pending in item.pending_finals for item in fresh):
                raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')

        revalidate()
        self.open_final_period(context, pending, revalidate)

    def history(self, item: MeterInstallation, title: str) -> Editor:
        editor = self._editor(f'Історія показників · {title}')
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
            editor.body.add_table(
                ('Місяць', 'Показники', *zone_headings),
                [(*row[:2], *row[first_column:end_column]) for row in rows],
                numeric_columns=tuple(range(2, len(zone_headings) + 2)),
                expanding_columns=(1,),
            )
        return editor

    def new_meter(self, context: HouseholdContext) -> Editor:
        return new_meter_editor(
            self.workflows, lambda title: self._editor(title, shown_tab=_INSTALLED), context,
        )

    def edit_meter(self, context: HouseholdContext, item: MeterInstallation, title: str) -> Editor:
        self.workflows.validate_context(context)
        editor = self._editor('Редагувати лічильник')
        if title != meter_title(item):
            editor.body.add_text(title)
        data = item.metadata
        editor.entry('name', 'Назва лічильника', meter_title(item))
        editor.entry('serial', 'Серійний номер (необов’язково)', data.serial_number)
        editor.entry('installed', 'Дата встановлення РРРР-ММ-ДД (необов’язково)', data.installed_on or '')
        if not item.installed:
            editor.entry('removed', 'Дата зняття РРРР-ММ-ДД (необов’язково)', data.removed_on or '')

        def save() -> None:
            metadata = MeterMetadata(editor.text('name').strip(), editor.text('serial').strip(),
                                     data.zone_names,
                                     physical_date(editor, 'installed'),
                                     None if item.installed else physical_date(editor, 'removed'))
            self.workflows.edit_meter_installation(context, item, metadata)

        editor.action('Зберегти', save)
        return editor

    def remove_meter(self, context: HouseholdContext, item: MeterInstallation, title: str) -> Editor:
        self.workflows.validate_context(context)
        editor = self._editor('Зняти лічильник', shown_tab=_REMOVED)
        editor.body.add_text(title)
        editor.entry('month', 'Місяць завершення обліку РРРР-ММ', kyiv_clock().strftime('%Y-%m'))
        editor.entry('removed', 'Дата зняття РРРР-ММ-ДД (необов’язково)')
        self._reading_fields(editor, item, 'Кінцевий показник')

        def save() -> None:
            values = tuple(reading(editor, channel.channel_id) for channel in item.snapshot.stream.channels)
            self.workflows.remove_meter_installation(context, item, editor.text('month').strip(), values,
                                                     physical_date(editor, 'removed'))

        editor.action('Зняти лічильник', save, role='danger')
        return editor

    @staticmethod
    def _reading_fields(editor: Editor, item: MeterInstallation, title: str) -> None:
        for channel_id, caption in installation_labels(item).items():
            editor.entry(channel_id, f'{title} · {caption}')

    def opening(self, context: HouseholdContext, item: MeterInstallation, title: str) -> Editor:
        if item not in self.workflows.meter_installations(context):
            raise ValueError('Лічильник змінився. Відкрийте форму знову.')
        form = self.workflows.meter_form(item.snapshot.stream.stream_id, 'install')
        editor = self._editor('Внести початкові показники')
        editor.body.add_text(title)
        editor.body.add_text(f'Місяць операції: {form.preparation.operation_month}')
        self._reading_fields(editor, item, 'Початковий показник')

        def save() -> None:
            values = tuple(ChannelValue(channel.channel_id, reading(editor, channel.channel_id))
                           for channel in item.snapshot.stream.channels)
            self.workflows.submit_meter(form, values)

        editor.action('Зберегти', save)
        return editor
