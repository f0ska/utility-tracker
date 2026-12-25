"""Household service configuration."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from core.metering import ChannelValue, MeasurementChannel
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS
from presentation.navigation import has_selected_household

from .page import HouseholdPage, label


class QtHouseholdServices(HouseholdPage):
    def refresh(self):
        self.start('Послуги оселі')
        if not has_selected_household(self.workflows):
            self.box.addWidget(label('Оберіть оселю'))
            return
        self.add('new', 'Додати послугу', self.new)
        presets = {(preset.key, preset.version) for preset in BUILT_IN_PRESETS.all()}
        for service in self.workflows.list_services():
            self.box.addWidget(label(f'{service.title} · {service.service_id}'))
            preset_service = (service.catalog_service_id is None
                              and (service.preset_key, service.preset_version) in presets)
            for action, caption, callback in (
                ('assignment', 'Рахунок і план з місяця', self.assignment),
                ('disable', 'Останній активний місяць', self.disable),
                ('resume', 'Відновити з місяця', self.resume),
                ('defaults', 'Типові обсяги', self.defaults),
                ('history', 'Історія призначень', self.history),
            ):
                if action in ('assignment', 'defaults') and not preset_service:
                    continue
                self.add((service.service_id, action), caption, lambda s=service, c=callback: c(s.service_id))

    def new(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Нова послуга')
        editor.choice('preset', 'Тип', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('title', 'Назва (наприклад, гаряча вода)')
        editor.entry('month', 'Перший місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        editor.choice('account', 'Рахунок оплати', [(a.account_id, a.title) for a in self.workflows.list_accounts()])
        editor.choice('plan', 'Тарифний план', [(p.plan_id, p.name) for p in self.workflows.list_plans()])
        editor.choice('submission', 'Рахунок подання', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()])
        def sources():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            preset = BUILT_IN_PRESETS.get(editor.key('preset'))
            streams = self.workflows.list_streams()
            selected_sources = {}
            for component in preset.components:
                if component.channel_key is None:
                    continue
                channel = next(c for c in preset.channels if c.key == component.channel_key)
                compatible = [(s.stream.stream_id, c.channel_id) for s in streams for c in s.stream.channels if c.role == channel.key and c.unit == channel.unit]
                selected_sources[component.key] = compatible
                editor.choice(('source', component.key), component.title, [(str(i), f'{stream} · {channel}') for i, (stream, channel) in enumerate(compatible)])
            def create():
                bindings = tuple((key, *items[int(editor.key(('source', key)))]) for key, items in selected_sources.items())
                self.workflows.create_service(context, preset.key, editor.text('title'), editor.text('month'), editor.key('account'), editor.key('plan'), submission_supplier_account_id=editor.key('submission') or None, bindings=bindings)
            editor.action('Створити послугу з вибраними джерелами', create)
        def stream():
            preset = BUILT_IN_PRESETS.get(editor.key('preset'))
            self.workflows.create_stream(context, tuple(MeasurementChannel(c.key, c.key, c.unit) for c in preset.channels))
            sources()
        editor.action('Створити новий порожній потік для цього типу', stream, close=False)
        editor.action('Обрати наявні джерела / підготувати створення', sources, close=False)
        return editor

    def assignment(self, service_id):
        editor = self.editor('Призначення з місяця')
        editor.entry('month', 'Місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        context = self.workflows.context
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.assignment_form(service_id, editor.text('month'))
            editor.choice('account', 'Рахунок оплати', [(a.account_id, a.title) for a in self.workflows.list_accounts()], form.account_id)
            editor.choice('plan', 'План', [(p.plan_id, p.name) for p in self.workflows.list_plans()], form.plan_id)
            editor.choice('submission', 'Рахунок подання', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()], form.submission_supplier_account_id or '')
            editor.action('Зберегти призначення', lambda: self.workflows.submit_assignment(replace(form, account_id=editor.key('account'), plan_id=editor.key('plan'), submission_supplier_account_id=editor.key('submission') or None)))
        editor.action('Завантажити місяць', load, close=False)
        return editor

    def disable(self, service_id):
        editor = self.editor('Вимкнути послугу')
        context = self.workflows.context
        editor.entry('month', 'Останній активний місяць РРРР-ММ')
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.disconnection_form(service_id, editor.text('month'))
            editor.box.addWidget(label(f'Неактивна з {form.effective_month}'))
            editor.action('Підтвердити вимкнення', lambda: self.workflows.submit_activity(form))
        editor.action('Перевірити', load, close=False)
        return editor

    def resume(self, service_id):
        editor = self.editor('Відновлення послуги')
        context = self.workflows.context
        editor.entry('month', 'Місяць відновлення РРРР-ММ')
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.resume_form(service_id, editor.text('month'))
            required = tuple(s for s in form.preparation.streams if s.stream.stream_id in form.preparation.required_opening_stream_ids)
            for snapshot in required:
                for channel in snapshot.stream.channels:
                    editor.entry((snapshot.stream.stream_id, channel.channel_id), f'{snapshot.stream.stream_id} · {channel.role} ({channel.unit})')
            editor.action('Відновити', lambda: self.workflows.submit_resume(form, tuple((s.stream.stream_id, tuple(ChannelValue(c.channel_id, Decimal(editor.text((s.stream.stream_id, c.channel_id)))) for c in s.stream.channels)) for s in required)))
        editor.action('Підготувати початкові показники', load, close=False)
        return editor

    def defaults(self, service_id):
        form = self.workflows.defaults_form(service_id)
        editor = self.editor('Типові обсяги послуги')
        service = next(s for s in self.workflows.list_services() if s.service_id == service_id)
        components = tuple(c for c in BUILT_IN_PRESETS.get(service.preset_key).components if c.charge_kind == 'quantity')
        old = {v.key: v.value for v in form.values}
        for component in components:
            editor.entry(component.key, component.title, old.get(component.key, ''))
        editor.action('Зберегти', lambda: self.workflows.submit_defaults(form, tuple(NamedValue(c.key, Decimal(editor.text(c.key))) for c in components)))
        return editor

    def history(self, service_id):
        assignments, activities = self.workflows.service_histories(service_id)
        editor = self.editor('Історія послуги')
        for assignment in assignments:
            editor.box.addWidget(label(f'{assignment.effective_month}: {assignment.account_id} · {assignment.plan_id} · подання {assignment.submission_supplier_account_id or "—"}'))
        for activity in activities:
            editor.box.addWidget(label(f'{activity.effective_month}: {"активна" if activity.active else "вимкнена"}'))
        return editor
