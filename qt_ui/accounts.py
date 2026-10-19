from typing import Protocol, cast

from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import AccountForm, SubmitAccounts


class AccountReader(Protocol):
    def account_form(self) -> AccountForm: ...


class AccountCallbacks(Protocol):
    def submit_account_form(self, command: SubmitAccounts) -> None: ...

    def open_balance_adjustment(self, account_key: str) -> None: ...


class QtAccounts:
    def __init__(
        self,
        workflows: AccountReader,
        callbacks: AccountCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._form: AccountForm | None = None
        self._entries: dict[str, QLineEdit] = {}
        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def refresh(self) -> None:
        from application.desktop_interfaces import DesktopWorkflows
        from qt_ui.households import QtHouseholdAccounts, household_mode
        if household_mode(self._workflows):
            if not hasattr(self, 'household'):
                self.household = QtHouseholdAccounts(cast(DesktopWorkflows, self._workflows), self.refresh)
            if self._root.widget() is not self.household.widget:
                self._root.takeWidget()
                self._root.setWidget(self.household.widget)
            self.household.refresh()
            return
        form = self._workflows.account_form()
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Account form contains duplicate field keys")
        if any(not field.account_key.strip() for field in form.fields):
            raise ValueError("Account form contains an empty account key")
        content = QWidget()
        layout = QVBoxLayout(content)
        title = QLabel("Особові рахунки")
        title.setProperty("role", "screen-title")
        layout.addWidget(title)
        grid = QGridLayout()
        entries: dict[str, QLineEdit] = {}
        for row, field in enumerate(form.fields):
            grid.addWidget(
                QLabel(f"{field.label} (Особовий рахунок):"),
                row,
                0,
            )
            entry = QLineEdit(field.initial)
            entry.setObjectName(field.key)
            grid.addWidget(entry, row, 1)
            entries[field.key] = entry
            adjustment = QPushButton("Скоригувати баланс")
            adjustment.setProperty("accountKey", field.account_key)
            adjustment.clicked.connect(
                lambda _checked=False, key=field.account_key:
                    self._callbacks.open_balance_adjustment(key)
            )
            grid.addWidget(adjustment, row, 2)
        layout.addLayout(grid)
        save = QPushButton("Зберегти рахунки")
        save.setObjectName("accounts-submit")
        save.clicked.connect(lambda _checked=False: self._submit())
        layout.addWidget(save)
        layout.addStretch(1)

        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None and previous is not getattr(getattr(self, 'household', None), 'widget', None):
            previous.deleteLater()
        self._form = form
        self._entries = entries

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        entry.setFocus()
        return entry.hasFocus()

    def _submit(self) -> None:
        if self._form is None:
            raise RuntimeError("Account form has not been loaded")
        self._callbacks.submit_account_form(self._form.submission({
            key: entry.text()
            for key, entry in self._entries.items()
        }))
