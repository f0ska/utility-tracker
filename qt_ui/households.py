"""Native household configuration controls over the shared desktop seam."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import SubmitHouseholdFinancial
from application.desktop_household_contract import SharedRateEdit
from application.desktop_interfaces import DesktopWorkflows
from core.households import HouseholdComponentBinding, HouseholdError
from core.metering import ChannelValue, MeasurementChannel
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import (
    channel_labels,
    episode_history,
    stream_label,
    tariff_schedule,
)


class KeyDropDown(QComboBox):
    def replace_choices(self, items, selected=None):
        self.blockSignals(True)
        self.clear()
        for key, title in items:
            self.addItem(title, key)
        self.setCurrentIndex(max(0, self.findData(selected)))
        self.blockSignals(False)

    def get_selected_key(self):
        return self.currentData()


def label(text):
    control = QLabel(text)
    control.setWordWrap(True)
    return control


def button(box, caption, callback):
    control = QPushButton(caption)
    control.clicked.connect(lambda _checked=False: callback())
    box.addWidget(control)
    return control


def has_selected_household(workflows) -> bool:
    context = getattr(workflows, 'context', None)
    return context is not None and context.household_id is not None


def clear(box):
    while box.count():
        item = box.takeAt(0)
        if widget := item.widget():
            widget.hide()
            widget.setParent(None)


class HouseholdEditor:
    """Retained forms own their commands even if the shell selection changes."""
    def __init__(self, title: str, on_success: Callable[[], None]):
        self.window = QDialog()
        self.window.setWindowTitle(title)
        self.window.resize(620, 500)
        layout = QVBoxLayout(self.window)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        content = QWidget()
        self.box = QVBoxLayout(content)
        scroll.setWidget(content)
        self.entries = {}
        self.choices = {}
        self.error = label('')
        self.box.addWidget(self.error)
        self.on_success = on_success
        self.save = None

    def entry(self, key, caption, initial: object = ''):
        self.box.addWidget(label(caption))
        entry = QLineEdit()
        entry.setText(str(initial))
        self.box.addWidget(entry)
        self.entries[key] = entry
        return entry

    def choice(self, key, caption, items, selected=None):
        self.box.addWidget(label(caption))
        control = KeyDropDown()
        control.replace_choices(items, selected)
        self.box.addWidget(control)
        self.choices[key] = control
        return control

    def text(self, key):
        return self.entries[key].text()

    def key(self, key):
        return self.choices[key].get_selected_key()

    def action(self, caption, callback, *, close=True):
        def submit():
            try:
                callback()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                self.error.setText(str(error))
                return
            self.error.setText('')
            if close:
                self.on_success()
                self.window.accept()
        control = button(self.box, caption, submit)
        self.save = control
        return control


class HouseholdPage:
    def __init__(self, workflows: DesktopWorkflows, on_success: Callable[[], None]):
        self.workflows = workflows
        self.on_success = on_success
        self.widget = QScrollArea()
        self.widget.setWidgetResizable(True)
        content = QWidget()
        self.box = QVBoxLayout(content)
        self.widget.setWidget(content)
        self.dialogs = []
        self.controls = {}

    def editor(self, title):
        editor = HouseholdEditor(title, self.changed)
        self.dialogs.append(editor)
        return editor

    def changed(self):
        self.refresh()
        self.on_success()

    def add(self, key, caption, callback):
        def invoke():
            try:
                editor = callback()
                if editor is not None:
                    editor.window.show()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                self.error.setText(str(error))
        self.controls[key] = button(self.box, caption, invoke)

    def start(self, title):
        clear(self.box)
        self.controls = {}
        self.box.addWidget(label(title))
        self.error = label('')
        self.box.addWidget(self.error)

    def refresh(self):
        self.start('Оселя')


class QtHouseholdShell(HouseholdPage):
    def refresh(self):
        self.start('Робочий простір')
        self.selector = KeyDropDown()
        context = self.workflows.context
        selected = context.household_id if context else None
        self.selector.replace_choices([(h.household_id, h.name) for h in self.workflows.list_households()], selected)
        if selected is None:
            self.selector.setPlaceholderText('Оберіть оселю')
            self.selector.setCurrentIndex(-1)
        self.box.addWidget(self.selector)
        self.selector.currentIndexChanged.connect(self.select)
        self.add('new', 'Нова оселя', self.new)

    def select(self, *_args):
        selected = self.selector.get_selected_key()
        if selected is None:
            return
        try:
            self.workflows.select_household(selected)
        except HouseholdError as error:
            self.refresh()
            self.box.addWidget(label(str(error)))
            return
        self.on_success()

    def new(self):
        context = self.workflows.context
        if context is None:
            raise ValueError('Робочий простір недоступний')
        editor = self.editor('Нова оселя')
        editor.entry('name', 'Назва')
        editor.entry('address', 'Адреса')
        editor.action('Створити', lambda: self.workflows.create_household(context, editor.text('name'), editor.text('address')))
        return editor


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


class QtHouseholdAccounts(HouseholdPage):
    def refresh(self):
        self.start('Рахунки оселі, включно з попередніми')
        self.add('supplier', 'Новий постачальник', self.supplier)
        self.add('supplier_account', 'Новий особовий рахунок', self.supplier_account)
        self.add('account', 'Новий фінансовий рахунок', self.account)
        for account in self.workflows.list_accounts():
            settlement = self.workflows.account_settlement(account.account_id)
            self.box.addWidget(label(f'{account.title} · {account.account_id} · баланс {settlement.balance}'))
            self.add(account.account_id, 'Платежі та коригування', lambda a=account: self.finance(a.account_id))

    def supplier(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Постачальник')
        editor.entry('name', 'Назва')
        editor.action('Створити', lambda: self.workflows.create_supplier(context, editor.text('name')))
        return editor

    def supplier_account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Особовий рахунок постачальника')
        editor.choice('supplier', 'Постачальник', [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.entry('number', 'Номер')
        editor.action('Створити', lambda: self.workflows.create_supplier_account(context, editor.key('supplier'), editor.text('number')))
        return editor

    def account(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Фінансовий рахунок')
        editor.entry('title', 'Назва')
        editor.choice('supplier_account', 'Особовий рахунок', [('', 'Не задано')] + [(a.supplier_account_id, a.account_number) for a in self.workflows.list_supplier_accounts()])
        editor.action('Створити', lambda: self.workflows.create_account(context, editor.text('title'), editor.key('supplier_account') or None))
        return editor

    def finance(self, account_id):
        editor = self.editor('Платежі попереднього / поточного рахунку')
        context = self.workflows.context
        assert context is not None
        editor.entry('month', 'Місяць РРРР-ММ', date.today().strftime('%Y-%m'))
        def load():
            if context != self.workflows.context:
                raise ValueError('Робочий простір змінився; відкрийте форму знову')
            form = self.workflows.financial_form(editor.text('month'), account_id=account_id)
            editor.entry('amount', 'Сума')
            editor.entry('date', 'Дата платежу РРРР-ММ-ДД', date.today().isoformat())
            editor.entry('reason', 'Причина коригування / скасування')
            editor.action('Оплатити рахунок', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(editor.text('amount')), paid_date=editor.text('date'))))
            editor.action('Скоригувати баланс (знак суми визначає напрям)', lambda: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal(editor.text('amount')), reason=editor.text('reason'))))
            for action, facts in (('reverse_payment', self.workflows.account_payments(context, account_id)), ('reverse_adjustment', self.workflows.account_adjustments(context, account_id))):
                for fact in facts:
                    editor.box.addWidget(label(f'{fact.month}: {fact.amount} · {fact.fact_id} · {fact.reason or ""}'))
                    editor.action(f'Скасувати {fact.fact_id}', lambda f=fact, a=action: self.workflows.submit_financial(SubmitHouseholdFinancial(form, 'reverse_payment' if a == 'reverse_payment' else 'reverse_adjustment', fact_id=f.fact_id, reason=editor.text('reason'))))
        editor.action('Завантажити історію та форму', load, close=False)
        return editor


class QtHouseholdTariffs(HouseholdPage):
    def refresh(self):
        self.start('Спільні тарифні плани')
        self.add('new', 'Новий план', self.new)
        for plan in self.workflows.list_plans():
            if not plan.structure_signature.startswith('{'):
                continue
            self.box.addWidget(label(f'{plan.name} · {plan.plan_id}'))
            self.box.addWidget(label(tariff_schedule(plan)))
            self.add(plan.plan_id, 'Редагувати / копіювати', lambda p=plan: self.edit(p.plan_id))

    def new(self):
        context = self.workflows.context
        assert context is not None
        editor = self.editor('Новий тарифний план')
        editor.choice('preset', 'Тип послуги', [(p.key, p.title) for p in BUILT_IN_PRESETS.all()])
        editor.entry('name', 'Назва')
        editor.choice('supplier', 'Постачальник', [('', 'Не задано')] + [(s.supplier_id, s.name) for s in self.workflows.list_suppliers()])
        editor.action('Створити', lambda: self.workflows.create_plan(context, editor.key('preset'), editor.text('name'), editor.key('supplier') or None))
        return editor

    def edit(self, plan_id):
        form = self.workflows.plan_form(plan_id)
        editor = self.editor(form.plan.name)
        editor.entry('name', 'Назва копії', form.plan.name + ' (копія)')
        editor.action('Копіювати план', lambda: self.workflows.copy_plan(form, editor.text('name')))
        editor.entry('effective_date', 'Ставки діють з РРРР-ММ-ДД', date.today().isoformat())
        for component in form.plan.components:
            editor.box.addWidget(label(component.title + ': ' + '; '.join(f'{r.effective_from}: {r.value}' for r in component.rates)))
            editor.entry(component.key, f'Нова ставка: {component.title}')
        def preview():
            edits = tuple(SharedRateEdit(c.key, editor.text('effective_date'), Decimal(editor.text(c.key)) if editor.text(c.key) else None) for c in form.plan.components)
            result = self.workflows.preview_plan(form, edits)
            editor.box.addWidget(label(f'Поточний місяць: {result.trusted_month}'))
            for attached in result.attached:
                editor.box.addWidget(label(' · '.join(attached)))
            editor.box.addWidget(label('Нарахування для явної корекції:'))
            for eligible in result.eligible:
                editor.box.addWidget(label(' · '.join(eligible)))
            editor.action('Лише зберегти ставки', lambda: self.workflows.confirm_plan(result, False))
            editor.action('Скоригувати всі показані нарахування', lambda: self.workflows.confirm_plan(result, True))
            editor.action('Скасувати попередній перегляд', lambda: self.workflows.cancel_plan(result))
        editor.action('Попередній перегляд', preview, close=False)
        return editor


class QtHouseholdMeters(HouseholdPage):
    def refresh(self):
        self.start('Лічильники оселі')
        screen = self.workflows.metering_screen()
        from application.desktop_metering_contract import HouseholdMeteringScreen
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
