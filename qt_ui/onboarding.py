"""Qt presentation for the framework-neutral initial configuration flow."""
from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.onboarding import (
    CompleteHouseholdConfiguration,
    HouseholdInitialService,
)


class QtInitialConfiguration(QWidget):
    def __init__(self, workflow, on_complete, on_cancel):
        super().__init__()
        self._workflow = workflow
        self._on_complete = on_complete
        self._on_cancel = on_cancel
        self._build_household(workflow.state(), QVBoxLayout(self))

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
