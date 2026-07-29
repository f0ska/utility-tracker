from collections.abc import Callable
from typing import Protocol

from PySide6.QtWidgets import (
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

from application.desktop_contract import RecalculationRequest, SubmitTariffs, TariffForm


class TariffReader(Protocol):
    def tariff_form(self) -> TariffForm: ...


class TariffCallbacks(Protocol):
    def submit_tariff_form(self, command: SubmitTariffs) -> None: ...


class QtTariffs:
    def __init__(
        self,
        workflows: TariffReader,
        callbacks: TariffCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._form: TariffForm | None = None
        self._entries: dict[str, QLineEdit] = {}
        self._root = QScrollArea()
        self._root.setWidgetResizable(True)
        self._root.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def widget(self) -> QScrollArea:
        return self._root

    def refresh(self) -> None:
        form = self._workflows.tariff_form()
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Tariff form contains duplicate field keys")
        content = QWidget()
        layout = QVBoxLayout(content)
        title = QLabel("Налаштування тарифів")
        title.setProperty("role", "screen-title")
        layout.addWidget(title)
        fields = QFormLayout()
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
        save = QPushButton("Зберегти тарифи")
        save.setObjectName("tariffs-submit")
        save.clicked.connect(lambda _checked=False: self._submit())
        layout.addWidget(save)
        layout.addStretch(1)

        previous = self._root.takeWidget()
        self._root.setWidget(content)
        if previous is not None:
            previous.deleteLater()
        self._form = form
        self._entries = entries

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None or not entry.isEnabled():
            return False
        entry.setFocus()
        return entry.hasFocus()

    def _submit(self) -> None:
        if self._form is None:
            raise RuntimeError("Tariff form has not been loaded")
        self._callbacks.submit_tariff_form(self._form.submission({
            key: entry.text()
            for key, entry in self._entries.items()
        }))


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
