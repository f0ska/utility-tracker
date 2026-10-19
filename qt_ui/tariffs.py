from collections.abc import Callable
from typing import Protocol, cast

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import (
    DesktopWorkflowError,
    LegacySubmitTariffs,
    QuantityDefaultsForm,
    RecalculationRequest,
    SubmitQuantityDefaults,
    SubmitTariffs,
    TariffForm,
)
from core.tariff_dates import normalize_effective_date


class TariffReader(Protocol):
    def tariff_form(self, effective_date: str | None = None, account_key: str | None = None) -> TariffForm: ...

    def quantity_defaults_form(self) -> QuantityDefaultsForm: ...


class TariffCallbacks(Protocol):
    def submit_tariff_form(self, command: SubmitTariffs | LegacySubmitTariffs) -> None: ...

    def submit_quantity_defaults_form(self, command: SubmitQuantityDefaults) -> None: ...

    def report_tariff_error(self, error: DesktopWorkflowError) -> None: ...


class QtTariffs:
    def __init__(
        self,
        workflows: TariffReader,
        callbacks: TariffCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._form: TariffForm | QuantityDefaultsForm | None = None
        self._entries: dict[str, QLineEdit] = {}
        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def refresh(self) -> None:
        from application.desktop_interfaces import DesktopWorkflows
        from qt_ui.households import QtHouseholdTariffs, household_mode
        if household_mode(self._workflows):
            if not hasattr(self, 'household'):
                self.household = QtHouseholdTariffs(cast(DesktopWorkflows, self._workflows), self.refresh)
            if self._root.widget() is not self.household.widget:
                self._root.takeWidget()
                self._root.setWidget(self.household.widget)
            self.household.refresh()
            return
        form = self._workflows.tariff_form()
        self._render(form)

    def refresh_editor(self, account_key, effective_date) -> None:
        self._render(self._workflows.tariff_form(effective_date, account_key), account_key)

    def _render(self, form: TariffForm | QuantityDefaultsForm, editor: str | None = None) -> None:
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Tariff form contains duplicate field keys")
        content = QWidget()
        layout = QVBoxLayout(content)
        title = QLabel("Налаштування тарифів")
        title.setProperty("role", "screen-title")
        layout.addWidget(title)
        if isinstance(form, TariffForm) and form.groups and editor is None:
            for group in form.groups:
                layout.addWidget(QLabel(group.title))
                for field in group.fields:
                    layout.addWidget(QLabel(f"{field.label}: {field.initial}"))
                edit = QPushButton("Змінити")
                edit.clicked.connect(
                    lambda _checked=False, key=group.account_key: self._open_group(key)
                )
                layout.addWidget(edit)
            if form.quantity_defaults:
                layout.addWidget(QLabel("Типові обсяги"))
                for field in form.quantity_defaults:
                    layout.addWidget(QLabel(f"{field.label}: {field.initial}"))
                defaults = QPushButton("Змінити обсяг")
                defaults.setObjectName("quantity-defaults-edit")
                defaults.clicked.connect(lambda _checked=False: self._open_quantity_defaults())
                layout.addWidget(defaults)
            layout.addStretch(1)
            previous = self._root.takeWidget()
            self._root.setWidget(content)
            if previous is not None and previous is not getattr(getattr(self, 'household', None), 'widget', None):
                previous.deleteLater()
            self._form = form
            self._entries = {}
            return
        fields = QFormLayout()
        if isinstance(form, TariffForm):
            self._effective_date = QDateEdit()
            self._effective_date.setObjectName("tariff-effective-date")
            self._effective_date.setCalendarPopup(True)
            date = QDate.fromString(form.effective_date, "yyyy-MM-dd")
            self._effective_date.setDate(date if date.isValid() else QDate.fromString(
                form.effective_date + "-01", "yyyy-MM-dd"))
            self._effective_date.dateChanged.connect(self._reload_effective_date)
            fields.addRow("Дата дії тарифу:", self._effective_date)
        entries: dict[str, QLineEdit] = {}
        for field in form.fields:
            entry = QLineEdit(
                "" if field.initial is None else str(field.initial)
            )
            entry.setObjectName(field.key)
            entry.setEnabled(field.editable)
            if field.lock_reason:
                entry.setToolTip(field.lock_reason)
            unit = f" ({field.unit})" if field.unit else ""
            fields.addRow(f"{field.label}{unit}:", entry)
            entries[field.key] = entry
        layout.addLayout(fields)
        save = QPushButton("Зберегти обсяг" if isinstance(form, QuantityDefaultsForm) else "Зберегти тарифи")
        save.setObjectName("quantity-defaults-submit" if isinstance(form, QuantityDefaultsForm) else "tariffs-submit")
        save.clicked.connect(lambda _checked=False: self._submit())
        layout.addWidget(save)
        layout.addStretch(1)

        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None and previous is not getattr(getattr(self, 'household', None), 'widget', None):
            previous.deleteLater()
        self._form = form
        self._entries = entries
        self._editor = editor

    def _open_group(self, account_key: str) -> None:
        form = self._workflows.tariff_form(account_key=account_key)
        self._render(form, account_key)

    def _open_quantity_defaults(self) -> None:
        self._render(self._workflows.quantity_defaults_form(), "quantity_defaults")

    def _reload_effective_date(self, date: QDate) -> None:
        try:
            self._render(self._workflows.tariff_form(
                date.toString("yyyy-MM-dd"), self._editor,
            ), self._editor)
        except DesktopWorkflowError as error:
            self._effective_date.setFocus()
            reporter = getattr(self._callbacks, "report_tariff_error", None)
            if reporter is not None:
                reporter(error)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None or not entry.isEnabled():
            return False
        entry.setFocus()
        return entry.hasFocus()

    def _submit(self) -> None:
        form = self._form
        if form is None:
            raise RuntimeError("Tariff form has not been loaded")
        if isinstance(form, TariffForm) and (
            self._effective_date.date().toString("yyyy-MM-dd") != normalize_effective_date(form.effective_date)
        ):
            self._reload_effective_date(self._effective_date.date())
            return
        values = {
            key: entry.text()
            for key, entry in self._entries.items()
        }
        if isinstance(form, QuantityDefaultsForm):
            self._callbacks.submit_quantity_defaults_form(form.submission(values))
        else:
            self._callbacks.submit_tariff_form(form.submission(values))


class QtRecalculationPrompt(QDialog):
    def __init__(
        self,
        request: RecalculationRequest,
        on_resolve: Callable[[bool], bool],
        on_cancel: Callable[[], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._on_resolve = on_resolve
        self._on_cancel = on_cancel
        self._cancelled = False
        self.setWindowTitle(request.title)
        layout = QVBoxLayout(self)
        message = QLabel(request.message)
        message.setWordWrap(True)
        layout.addWidget(message)
        buttons = QDialogButtonBox()
        recalculate = buttons.addButton(
            request.recalculate_label,
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        recalculate.setObjectName("recalculate")
        save_only = buttons.addButton(
            request.save_only_label,
            QDialogButtonBox.ButtonRole.ActionRole,
        )
        save_only.setObjectName("save-only")
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Скасувати")
        recalculate.clicked.connect(
            lambda _checked=False: self._resolve(True)
        )
        save_only.clicked.connect(
            lambda _checked=False: self._resolve(False)
        )
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reject(self) -> None:
        if not self._cancelled:
            self._cancelled = True
            self._on_cancel()
        super().reject()

    def _resolve(self, recalculate: bool) -> None:
        if self._on_resolve(recalculate):
            self.accept()
