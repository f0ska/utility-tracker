"""Qt presentation for the framework-neutral initial configuration flow."""
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.onboarding import (
    CompleteHouseholdConfiguration,
    CompleteInitialConfiguration,
    HouseholdInitialService,
    OnboardingError,
)


class QtInitialConfiguration(QWidget):
    def __init__(self, workflow, on_complete, on_cancel):
        super().__init__()
        self._workflow = workflow
        self._on_complete = on_complete
        self._on_cancel = on_cancel
        self._selected = set()
        self._accounts = {}
        self._preset_accounts = {}
        self._checks = {}
        layout = QVBoxLayout(self)
        state = workflow.state()
        if getattr(state, "household_setup", False):
            self._build_household(state, layout)
            return
        layout.addWidget(QLabel("Початкове налаштування"))
        layout.addWidget(QLabel("Оберіть послуги"))
        for preset in state.presets:
            check = QCheckBox(preset.title)
            check.toggled.connect(lambda checked, key=preset.key: self._toggle(key, checked))
            self._checks[preset.key] = check
            layout.addWidget(check)
            entry = QLineEdit()
            entry.setPlaceholderText(f"Особовий рахунок: {preset.title}")
            self._accounts[preset.account_key] = entry
            self._preset_accounts[preset.key] = preset.account_key
            layout.addWidget(entry)
        self.error = QLabel()
        layout.addWidget(self.error)
        layout.addWidget(QLabel(state.helper))
        actions = QHBoxLayout()
        cancel = QPushButton("Скасувати")
        cancel.clicked.connect(on_cancel)
        complete = QPushButton("Продовжити")
        complete.clicked.connect(self._complete)
        actions.addWidget(cancel)
        actions.addWidget(complete)
        layout.addLayout(actions)

    def _toggle(self, key, checked):
        (self._selected.add if checked else self._selected.discard)(key)
        if key == "gas" and checked:
            self._checks["gas_dist"].setChecked(True)

    def _complete(self):
        try:
            accounts = {
                self._preset_accounts[key]: self._accounts[self._preset_accounts[key]].text()
                for key in self._selected
            }
            self._workflow.complete(CompleteInitialConfiguration(tuple(self._selected), accounts))
        except (OnboardingError, RuntimeError) as error:
            self.error.setText(str(error))
            return
        self._on_complete()

    def _build_household(self, state, layout):
        content = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        layout = QVBoxLayout(content)
        self._household_layout = layout
        from datetime import datetime, timedelta

        self.name = QLineEdit()
        self.name.setPlaceholderText('Назва оселі')
        self.address = QLineEdit()
        self.address.setPlaceholderText('Адреса (необов’язково)')
        self.month = QLineEdit((datetime.now().replace(day=1) - timedelta(days=1)).strftime('%Y-%m'))
        self.month.setPlaceholderText('Перший місяць YYYY-MM')
        for widget in (QLabel('Нова оселя: старі записи не переносяться'), self.name, self.address, self.month):
            layout.addWidget(widget)
        self.rows = []
        self.add_buttons = {}
        for preset in state.presets:
            button = QPushButton(f'Додати: {preset.title}')
            button.clicked.connect(lambda _checked=False, p=preset: self._add_household_service(p))
            self.add_buttons[preset.key] = button
            layout.addWidget(button)
        self.error = QLabel()
        layout.addWidget(self.error)
        helper = QLabel(state.helper)
        helper.setWordWrap(True)
        layout.addWidget(helper)
        self.cancel = QPushButton('Скасувати')
        self.cancel.clicked.connect(self._on_cancel)
        self.complete = QPushButton('Створити оселю')
        self.complete.clicked.connect(self._complete_household)
        layout.addWidget(self.cancel)
        layout.addWidget(self.complete)

    def _add_household_service(self, preset):
        box = QWidget()
        layout = QVBoxLayout(box)
        title = QLineEdit(preset.title)
        title.setPlaceholderText('Назва послуги')
        account = QLineEdit()
        account.setPlaceholderText('Особовий рахунок (необов’язково)')
        layout.addWidget(title)
        layout.addWidget(account)
        rates, openings = {}, {}
        for component in preset.components:
            entry = QLineEdit()
            entry.setPlaceholderText(f'Ставка: {component.title}')
            rates[component.key] = entry
            layout.addWidget(entry)
        present = QCheckBox('Лічильник встановлено: ввести початкові показники вручну')
        if preset.channels:
            layout.addWidget(present)
        for channel in preset.channels:
            entry = QLineEdit()
            entry.setPlaceholderText(f'Початковий показник: {channel.title}')
            openings[channel.key] = entry
            layout.addWidget(entry)
        row = (preset.key, title, account, rates, openings, present, box)
        self.rows.append(row)
        remove = QPushButton('Прибрати цю послугу')
        def remove_row():
            self.rows.remove(row)
            self._household_layout.removeWidget(box)
            box.deleteLater()
        remove.clicked.connect(remove_row)
        layout.addWidget(remove)
        self._household_layout.addWidget(box)

    def _complete_household(self):
        command = CompleteHouseholdConfiguration(self.name.text(), self.address.text(), self.month.text(), tuple(
            HouseholdInitialService(key, title.text(), account.text(), tuple((k, e.text()) for k, e in rates.items()), tuple((k, e.text()) for k, e in openings.items()) if present.isChecked() else None)
            for key, title, account, rates, openings, present, _box in self.rows
        ))
        try:
            self._workflow.complete(command)
        except (ValueError, RuntimeError) as error:
            self.error.setText(str(error))
            return
        self.error.setText('')
        self._on_complete()
