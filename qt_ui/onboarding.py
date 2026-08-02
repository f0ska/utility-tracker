"""Qt presentation for the framework-neutral initial configuration flow."""
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from application.onboarding import CompleteInitialConfiguration, OnboardingError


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
