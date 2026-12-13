"""Household meter configuration and lifecycle."""
from decimal import Decimal

from PySide6.QtCore import Qt

from core.households import HouseholdComponentBinding
from core.metering import ChannelValue, MeasurementChannel
from presentation.household_display import (
    channel_labels,
    episode_history,
    stream_label,
)

from .page import HouseholdPage, KeyDropDown, label


class QtHouseholdMeters(HouseholdPage):
    def refresh(self):
        self.start('Лічильники оселі')
        screen = self.workflows.metering_screen()
        from application.desktop.metering_contract import HouseholdMeteringScreen
        if not isinstance(screen, HouseholdMeteringScreen):
            raise ValueError('Оберіть оселю')
        self.screen = screen
        household = next(h for h in self.workflows.list_households() if h.household_id == screen.household_id)
        self.stream_labels = {s.stream.stream_id: stream_label(s.stream, i) for i, s in enumerate(screen.streams, 1)}
        self.channel_labels = {s.stream.stream_id: channel_labels(s.stream) for s in screen.streams}
        self.box.addWidget(label(f'Оселя: {household.name}'))
        self.services = KeyDropDown()
        self.services.replace_choices([(s.service.service_id, s.service.title) for s in screen.services if s.preset is not None])
        self.box.addWidget(self.services)
        self.add('create', 'Створити окремий потік для вибраної послуги', self.create)
        self.add('binding', 'Прив’язати складові до потоку', self.binding)
        for key in ('create', 'binding'):
            self.controls[key].setEnabled(self.services.get_selected_key() is not None)
        self.streams = KeyDropDown()
        self.streams.replace_choices([(s.stream.stream_id, self.stream_labels[s.stream.stream_id]) for s in screen.streams])
        self.box.addWidget(self.streams)
        self.state = label('')
        self.history = label('')
        self.history.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.box.addWidget(self.state)
        self.box.addWidget(self.history)
        self.streams.currentIndexChanged.connect(lambda *_args: self.show_stream())
        self.add('install', 'Лічильник є / встановити з ручними початковими показниками', lambda: self.operation('install'))
        self.add('absent', 'Лічильника немає', self.absent)
        self.add('remove', 'Зняти лічильник', lambda: self.operation('remove'))
        self.show_stream()

    def show_stream(self):
        snapshot = next((s for s in self.screen.streams if s.stream.stream_id == self.streams.get_selected_key()), None)
        self.state.setText('')
        self.history.setText('')
        if snapshot is None:
            return
        opened = any(e.closing is None for e in snapshot.episodes)
        self.state.setText('Лічильник встановлено' if opened else 'Лічильника немає — доступні рахунок постачальника та оплата')
        self.controls['install'].setEnabled(not opened)
        self.controls['absent'].setEnabled(not snapshot.episodes)
        self.controls['remove'].setEnabled(opened)
        self.history.setText(episode_history(snapshot))

    def create(self):
        context = self.screen.context
        selected = next((s for s in self.screen.services if s.service.service_id == self.services.get_selected_key()), None)
        if selected is None or selected.preset is None:
            raise ValueError('Оберіть послугу зі стандартним типом')
        self.workflows.create_stream(context, tuple(MeasurementChannel(c.key, c.key, c.unit) for c in selected.preset.channels))
        self.changed()

    def absent(self):
        self.state.setText('Лічильника немає. Потік збережено без епізоду; рахунок постачальника та оплата доступні у нарахуваннях.')

    def binding(self):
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
        editor = self.editor('Встановлення' if action == 'install' else 'Зняття')
        editor.box.addWidget(label(f'Місяць операції: {form.preparation.operation_month}'))
        for channel in form.preparation.snapshot.stream.channels:
            editor.entry(channel.channel_id, channel_labels(form.preparation.snapshot.stream)[channel.channel_id])
        editor.action('Зберегти', lambda: self.workflows.submit_meter(form, tuple(ChannelValue(c.channel_id, Decimal(editor.text(c.channel_id))) for c in form.preparation.snapshot.stream.channels)))
        return editor
