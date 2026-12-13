"""Household meter configuration and lifecycle."""
# pyright: reportMissingImports=false
from decimal import Decimal

from application.desktop.metering_contract import HouseholdMeteringScreen
from core.households import (
    HouseholdComponentBinding,
)
from core.metering import ChannelValue, MeasurementChannel
from gtk_ui.controls import KeyDropDown, label
from gtk_ui.form_style import (
    choice_row,
    section,
)
from presentation.household_display import (
    episode_history,
)

from .meter_labels import meter_captions
from .page import HouseholdPage


class GtkHouseholdMeters(HouseholdPage):
    def __init__(self, workflows, on_success, *, allow_presets=True, open_final_period=None):
        super().__init__(workflows, on_success)
        self.allow_presets = allow_presets
        self.open_final_period = open_final_period

    def refresh(self):
        self.start('Лічильники оселі')
        screen = self.workflows.metering_screen()
        if not isinstance(screen, HouseholdMeteringScreen):
            raise ValueError('Оберіть оселю')
        self.screen = screen
        household = next(h for h in self.workflows.list_households() if h.household_id == screen.household_id)
        self.stream_labels, self.channel_labels = meter_captions(screen)
        self.content.append(label(f'Оселя: {household.name}'))
        self.add('named', 'Додати лічильник', self.new_meter)
        if self.allow_presets:
            self.content = section('Послуга та зв’язки', card=True)
            self.box.append(self.content)
            self.services = KeyDropDown()
            self.services.replace_choices([(s.service.service_id, s.service.title) for s in screen.services if s.preset is not None])
            choice_row(self.content, 'Послуга', self.services, 'Спочатку додайте послугу')
            self.add('create', 'Створити окремий потік для вибраної послуги', self.create)
            self.add('binding', 'Прив’язати складові до потоку', self.binding)
            for key in ('create', 'binding'):
                self.controls[key].set_sensitive(self.services.get_selected_key() is not None)
        self.content = section('Потік, стан та історія', card=True)
        self.box.append(self.content)
        self.streams = KeyDropDown()
        self.streams.replace_choices(list(self.stream_labels.items()), getattr(self, 'selected_stream', None))
        choice_row(self.content, 'Потік', self.streams, 'Спочатку створіть потік')
        self.state = label('')
        self.history = label('')
        self.history.set_selectable(True)
        self.content.append(self.state)
        self.content.append(self.history)
        self.streams.connect('notify::selected', lambda *_args: self.show_stream())
        self.add('install', 'Лічильник є / встановити з ручними початковими показниками', lambda: self.operation('install'))
        self.add('absent', 'Лічильника немає', self.absent)
        self.add('remove', 'Зняти лічильник', lambda: self.operation('remove'), style='btn-danger')
        self.show_stream()

    def new_meter(self):
        context = self.screen.context
        editor = self.editor('Новий лічильник')
        editor.entry('name', 'Назва лічильника')
        registers = editor.page.add_section('Регістри')
        editor.page.body.reorder_child_after(editor.actions, registers)
        count = 0

        def add_register():
            nonlocal count
            count += 1
            editor.box = registers
            editor.entry(('register', count), f'Назва регістра {count}', 'Основний' if count == 1 else '')
            editor.entry(('unit', count), f'Одиниця виміру регістра {count}')

        def save():
            self.workflows.validate_context(context)
            channels = tuple(MeasurementChannel(
                str(index), editor.text(('register', index)).strip(), editor.text(('unit', index)).strip(),
            ) for index in range(1, count + 1))
            meter = self.workflows.create_named_meter(context, editor.text('name'), channels)
            self.selected_stream = meter.snapshot.stream.stream_id

        add_register()
        editor.action('Додати регістр', add_register, close=False)
        editor.action('Зберегти лічильник', save)
        return editor

    def show_stream(self):
        self.selected_stream = self.streams.get_selected_key()
        previous_action = self.controls.pop('final-readings', None)
        if previous_action is not None:
            previous_action.get_parent().remove(previous_action)
        snapshot = next((s for s in self.screen.streams if s.stream.stream_id == self.selected_stream), None)
        self.state.set_text('')
        self.history.set_text('')
        if snapshot is None:
            for key in ('install', 'absent', 'remove'):
                self.controls[key].set_sensitive(False)
            return
        opened = any(e.closing is None for e in snapshot.episodes)
        self.state.set_text('Лічильник встановлено' if opened else 'Лічильника немає — доступні рахунок постачальника та оплата')
        self.controls['install'].set_sensitive(not opened)
        self.controls['absent'].set_sensitive(not snapshot.episodes)
        self.controls['remove'].set_sensitive(opened)
        self.history.set_text(episode_history(snapshot, labels=self.channel_labels[snapshot.stream.stream_id]))
        meter = next((m for m in self.screen.meters if m.snapshot.stream.stream_id == self.selected_stream), None)
        pending = meter.pending_final if meter is not None else None
        if pending is None or not pending.actionable or self.open_final_period is None:
            return
        rendered = self.screen

        def navigate():
            self.workflows.validate_context(rendered.context)
            if self.controls.get('final-readings') is not action:
                raise ValueError('Вибір лічильника змінився. Відкрийте розділ знову.')
            fresh = self.workflows.metering_screen(pending.household_id)
            if not isinstance(fresh, HouseholdMeteringScreen) or not any(
                m.pending_final == pending for m in fresh.meters
            ):
                raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')
            self.open_final_period(pending.month)

        self.add('final-readings', f'Відкрити показники за {pending.month}', navigate)
        action = self.controls['final-readings']

    def create(self):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        context = self.screen.context
        selected = next((s for s in self.screen.services if s.service.service_id == self.services.get_selected_key()), None)
        if selected is None or selected.preset is None:
            raise ValueError('Оберіть послугу зі стандартним типом')
        self.workflows.create_stream(context, tuple(MeasurementChannel(c.key, c.key, c.unit) for c in selected.preset.channels))
        self.changed()

    def absent(self):
        self.state.set_text('Лічильника немає. Потік збережено без епізоду; рахунок постачальника та оплата доступні у нарахуваннях.')

    def binding(self):
        if not self.allow_presets:
            raise ValueError('Налаштування підключень оселі ще недоступне')
        selected = next((s for s in self.screen.services if s.service.service_id == self.services.get_selected_key()), None)
        if selected is None or selected.preset is None:
            raise ValueError('Оберіть послугу зі стандартним типом')
        context = self.screen.context
        editor = self.editor('Джерела складових послуги')
        choices = {}
        for component in selected.preset.components:
            if component.channel_key is None:
                continue
            channel = next(c for c in selected.preset.channels if c.key == component.channel_key)
            sources = [(s.stream.stream_id, c.channel_id) for s in self.screen.streams for c in s.stream.channels if c.unit == channel.unit and c.role == component.channel_key]
            choices[component.key] = sources
            editor.choice(component.key, component.title, [(str(i), f'{self.stream_labels[s]} · {self.channel_labels[s][c]}') for i, (s, c) in enumerate(sources)])
        def save():
            bindings = tuple(HouseholdComponentBinding(context.household_id or '', selected.service.service_id, component, *sources[int(editor.key(component))]) for component, sources in choices.items())
            self.workflows.replace_service_bindings(context, selected.service.service_id, bindings, expected_revision=selected.service.revision)
        editor.action('Зберегти зв’язки (спільний потік лише явно)', save)
        return editor

    def operation(self, action):
        form = self.workflows.meter_form(self.streams.get_selected_key() or '', action)
        stream = form.preparation.snapshot.stream
        editor = self.editor('Встановлення' if action == 'install' else 'Зняття')
        editor.box.append(label(self.stream_labels[stream.stream_id]))
        editor.box.append(label(f'Місяць операції: {form.preparation.operation_month}'))
        for channel in stream.channels:
            editor.entry(channel.channel_id, self.channel_labels[stream.stream_id][channel.channel_id])
        editor.action('Зберегти', lambda: self.workflows.submit_meter(form, tuple(ChannelValue(c.channel_id, Decimal(editor.text(c.channel_id))) for c in form.preparation.snapshot.stream.channels)), style='btn-danger' if action == 'remove' else 'btn-primary')
        return editor
