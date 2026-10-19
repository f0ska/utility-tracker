"""Qt controls for the shared metering capability."""
from collections.abc import Callable
from typing import cast

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import (
    ConflictError,
    DesktopWorkflowError,
    MutationResult,
    RefreshTarget,
)
from application.desktop_interfaces import DesktopMeteringWorkflows
from application.desktop_metering_contract import (
    MeteringBindingForm,
    MeteringScreen,
    MeterPreparation,
    SubmitMeteringPreparation,
)


class QtMeteringEditor(QDialog):
    def __init__(self, workflows: DesktopMeteringWorkflows, form: MeterPreparation | MeteringBindingForm,
                 on_success: Callable[[MutationResult], None], parent: QWidget | None = None):
        super().__init__(parent)
        self.form = form
        self.workflows = workflows
        self.on_success = on_success
        self.entries: dict[str, QLineEdit] = {}
        self.sources: dict[int, QComboBox] = {}
        self.setWindowTitle('Лічильники')
        layout = QVBoxLayout(self)
        fields = QFormLayout()
        layout.addLayout(fields)
        self.confirm = QCheckBox('Підтверджую початкові показники зі збереженого місяця')
        if isinstance(form, MeterPreparation):
            fields.addRow('Місяць дії:', QLabel(form.operation_month))
            if form.warning:
                layout.addWidget(QLabel(form.warning))
            if form.baseline_source_month:
                fields.addRow('Джерело початкових показників:', QLabel(form.baseline_source_month))
            candidates = {c.channel_id: str(c.value) for c in form.baseline_candidates}
            for field in form.fields:
                entry = QLineEdit(candidates.get(field.channel_id, ''))
                entry.setObjectName(field.channel_id)
                fields.addRow(f'{field.role} ({field.unit}):', entry)
                self.entries[field.channel_id] = entry
            if form.baseline_candidates:
                layout.addWidget(self.confirm)
        else:
            layout.addWidget(QLabel(form.title))
            layout.addWidget(QLabel('Ролі оплати та подання незалежні. Наявні реквізити оплати й звітів залишаються у «Рахунки».'))
            old = {c.component_id: (c.stream_id, c.channel_id) for c in form.expected.components} if form.expected else {}
            for component in form.components:
                combo = QComboBox()
                combo.addItem('Оберіть джерело', None)
                for source in form.sources:
                    if source.unit == component.measurement_unit:
                        combo.addItem(source.label, (source.stream_id, source.channel_id))
                combo.setCurrentIndex(next((i for i in range(combo.count())
                                            if combo.itemData(i) == old.get(component.component_id)), 0))
                combo.setEnabled(not form.sources_pinned)
                fields.addRow(component.title, combo)
                self.sources[component.component_id] = combo
            self.payment = QComboBox()
            self.submission = QComboBox()
            for combo, value in ((self.payment, form.expected.payment_supplier_account_id if form.expected else None),
                                 (self.submission, form.expected.submission_supplier_account_id if form.expected else None)):
                combo.addItem('Не задано', None)
                for account in form.accounts:
                    combo.addItem(account.label, account.key)
                combo.setCurrentIndex(max(0, combo.findData(value)))
            fields.addRow('Рахунок для оплати:', self.payment)
            fields.addRow('Рахунок для подання:', self.submission)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.save = QPushButton('Зберегти')
        self.save.clicked.connect(self._submit)
        layout.addWidget(self.save)
        close = QPushButton('Закрити / відкрити заново')
        close.clicked.connect(self.reject)
        layout.addWidget(close)

    def _submit(self):
        try:
            if isinstance(self.form, MeterPreparation):
                result = self.workflows.submit_metering_preparation(SubmitMeteringPreparation(
                    self.form, {key: entry.text() for key, entry in self.entries.items()}, self.confirm.isChecked()))
            else:
                selections = {key: combo.currentData() for key, combo in self.sources.items()}
                if any(source is None for source in selections.values()):
                    self.error.setText('Оберіть джерело для кожної складової')
                    return
                result = self.workflows.submit_metering_binding(self.form.submission(selections, self.payment.currentData(), self.submission.currentData()))
        except DesktopWorkflowError as error:
            self.error.setText(str(error))
            if isinstance(error, ConflictError):
                self.save.setEnabled(False)
            return
        self.on_success(result)
        self.accept()


class QtMetering:
    def __init__(self, workflows: DesktopMeteringWorkflows, on_success: Callable[[MutationResult], None]):
        self.workflows = workflows
        self.on_success = on_success
        self.household_id: str | None = None
        self.dialogs: list[QtMeteringEditor] = []
        self.widget = QScrollArea()
        self.widget.setWidgetResizable(True)
        body = QWidget()
        self.legacy_body = body
        self._creation_context = getattr(workflows, "context", None)
        self.widget.setWidget(body)
        self.layout = QVBoxLayout(body)
        self.households = QComboBox()
        self.layout.addWidget(QLabel('Оселя'))
        self.layout.addWidget(self.households)
        self.households.activated.connect(self._select_household)
        self.name = self._entry('Назва нової оселі')
        self.address = self._entry('Адреса (необов’язково)')
        self.create_household = self._button('Створити оселю', lambda: self.workflows.create_metering_household(self.name.text(), self.address.text(), context=self._creation_context))
        self.supplier_name = self._entry('Назва постачальника')
        self.create_supplier = self._button('Створити постачальника', lambda: self.workflows.create_metering_supplier(self.supplier_name.text(), context=self._creation_context))
        self.suppliers = QComboBox()
        self.layout.addWidget(self.suppliers)
        self.account_number = self._entry('Особовий рахунок')
        self.create_account = self._button('Створити особовий рахунок', lambda: self.workflows.create_metering_account(self.household_id or '', self.suppliers.currentData() or '', self.account_number.text(), context=self._creation_context))
        self.accounts = QLabel()
        self.accounts.setWordWrap(True)
        self.layout.addWidget(self.accounts)
        self.services = QComboBox()
        self.layout.addWidget(QLabel('Шаблон послуги / налаштування зв’язків'))
        self.layout.addWidget(self.services)
        self.create_stream = self._button('Створити потік', lambda: self.workflows.create_metering_stream(self.household_id or '', self.services.currentData() or '', context=self._creation_context))
        self.bind = QPushButton('Налаштувати джерела та ролі рахунків')
        self.bind.clicked.connect(self._binding)
        self.layout.addWidget(self.bind)
        self.streams = QComboBox()
        self.streams.activated.connect(self._show_stream)
        self.layout.addWidget(self.streams)
        self.state = QLabel()
        self.layout.addWidget(self.state)
        self.history = QLabel()
        self.history.setWordWrap(True)
        self.history.setTextInteractionFlags(self.history.textInteractionFlags())
        self.layout.addWidget(self.history)
        self.adopt_present = QPushButton('Почати облік: лічильник є')
        self.adopt_absent = QPushButton('Почати облік: лічильника немає')
        self.install = QPushButton('Встановити')
        self.remove = QPushButton('Зняти')
        for button, action, presence in ((self.adopt_present, 'adoption', True), (self.adopt_absent, 'adoption', False),
                                         (self.install, 'install', None), (self.remove, 'remove', None)):
            button.clicked.connect(lambda _checked=False, a=action, p=presence: self._prepare(a, p))
            self.layout.addWidget(button)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.layout.addWidget(self.error)

    def _entry(self, label):
        self.layout.addWidget(QLabel(label))
        entry = QLineEdit()
        self.layout.addWidget(entry)
        return entry

    def _button(self, label, mutation):
        button = QPushButton(label)
        button.clicked.connect(lambda: self._mutate(mutation))
        self.layout.addWidget(button)
        return button

    def _mutate(self, mutation):
        try:
            if self._creation_context != getattr(self.workflows, "context", None):
                raise ConflictError("Робочий простір змінився; відкрийте форму знову")
            result = mutation()
        except DesktopWorkflowError as error:
            self.error.setText(str(error))
            return
        self.error.clear()
        self.refresh()
        self.on_success(result)

    def _select_household(self, _index):
        self.household_id = self.households.currentData()
        self.refresh()

    @staticmethod
    def _choices(combo, choices, selected=None):
        old = selected if selected is not None else combo.currentData()
        combo.clear()
        for choice in choices:
            combo.addItem(choice.label, choice.key)
        combo.setCurrentIndex(max(0, combo.findData(old)) if combo.count() else -1)

    def refresh(self):
        from application.desktop_interfaces import DesktopWorkflows
        from qt_ui.households import QtHouseholdMeters, household_mode
        if household_mode(self.workflows):
            if not hasattr(self, 'household'):
                self.household = QtHouseholdMeters(cast(DesktopWorkflows, self.workflows), lambda: self.on_success(MutationResult('Збережено', frozenset(RefreshTarget))))
            if self.widget.widget() is not self.household.widget:
                self.widget.takeWidget()
                self.widget.setWidget(self.household.widget)
            self.household.refresh()
            return
        if self.widget.widget() is not self.legacy_body:
            self.widget.takeWidget()
            self.widget.setWidget(self.legacy_body)
        screen = self.workflows.metering_screen(self.household_id)
        assert isinstance(screen, MeteringScreen)
        self.screen = screen
        self.household_id = screen.household_id
        self._choices(self.households, screen.households, screen.household_id)
        self._choices(self.suppliers, screen.suppliers)
        self._choices(self.services, screen.services)
        self.accounts.setText('Особові рахунки: ' + '; '.join(a.label for a in screen.accounts))
        old = self.streams.currentData()
        self.streams.clear()
        for stream in screen.streams:
            self.streams.addItem(stream.label, stream.snapshot.stream.stream_id)
        self.streams.setCurrentIndex(max(0, self.streams.findData(old)) if self.streams.count() else -1)
        self._show_stream()

    def _show_stream(self, _index=None):
        view = next((s for s in self.screen.streams if s.snapshot.stream.stream_id == self.streams.currentData()), None)
        for button in (self.adopt_present, self.adopt_absent, self.install, self.remove):
            button.setVisible(False)
        if view is None:
            self.state.setText('Створіть потік і налаштуйте зв’язки послуги')
            self.history.clear()
            return
        opened = any(e.closing is None for e in view.snapshot.episodes)
        self.state.setText(('Активний лічильник' if opened else 'Лічильника немає') if view.activated else 'Облік ще не розпочато')
        lines = []
        for number, episode in enumerate(sorted(view.snapshot.episodes, key=lambda e: e.opening), 1):
            def values(items):
                return ', '.join(f'{v.channel_id}: {v.value}' for v in items)
            lines.append(f'Епізод {number}: {episode.opening.month} ({values(episode.opening_values)}) → ' +
                         (f'знято {episode.closing.month} ({values(episode.closing_values or ())})' if episode.closing else 'відкритий'))
        self.history.setText('\n'.join(lines))
        if view.activated:
            (self.remove if opened else self.install).setVisible(True)
        elif not view.snapshot.episodes:
            self.adopt_present.setVisible(True)
            self.adopt_absent.setVisible(True)
        else:
            self.state.setText('Історія існує; початкова активація такої історії не підтримується')

    def _open(self, loader):
        try:
            form = loader()
        except DesktopWorkflowError as error:
            self.error.setText(str(error))
            return
        dialog = QtMeteringEditor(self.workflows, form, self._success, self.widget)
        self.dialogs.append(dialog)
        dialog.show()

    def _success(self, result):
        self.refresh()
        self.on_success(result)

    def _binding(self):
        self._open(lambda: self.workflows.metering_binding_form(self.household_id or '', self.services.currentData() or ''))

    def _prepare(self, action, presence):
        self._open(lambda: self.workflows.prepare_adoption(self.household_id or '', self.streams.currentData() or '', presence)
                   if action == 'adoption' else self.workflows.prepare_operation(self.household_id or '', self.streams.currentData() or '', action))
