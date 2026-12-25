from collections.abc import Callable

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import PeriodForm, PeriodFormMode, SubmitPeriod


class QtPeriodForm(QDialog):
    """Qt adapter for create/amend period inputs."""

    def __init__(
        self,
        form: PeriodForm,
        on_submit: Callable[[SubmitPeriod], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._validate(form)
        self._form = form
        self._on_submit = on_submit
        self._entries: dict[str, QLineEdit] = {}
        self.setWindowTitle(
            "Редагування показників"
            if form.mode.value == "amend"
            else "Зареєструвати показники"
        )

        layout = QVBoxLayout(self)
        period = QLineEdit(form.period)
        period.setObjectName("period")
        period.setReadOnly(True)
        layout.addWidget(QLabel("Період (РРРР-ММ):"))
        layout.addWidget(period)

        for group in form.groups:
            box = QGroupBox(group.title)
            fields = QFormLayout(box)
            if group.reading_status:
                message = QLabel(group.reading_status)
                message.setWordWrap(True)
                fields.addRow(message)
            for field in group.fields:
                entry = QLineEdit(
                    "" if field.initial is None else str(field.initial)
                )
                entry.setObjectName(field.key)
                entry.setEnabled(field.editable)
                if field.lock_reason:
                    entry.setToolTip(field.lock_reason)
                unit = f" ({field.unit})" if field.unit else ""
                fields.addRow(f"{field.label}{unit}:", entry)
                self._entries[field.key] = entry
            layout.addWidget(box)

        buttons = QDialogButtonBox()
        save = buttons.addButton(
            "Зберегти",
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        save.setObjectName("period-submit")
        save.setProperty("role", "primary")
        self._save = save
        if form.context is not None and form.context.household_id is not None:
            save.setEnabled(form.mode is PeriodFormMode.CREATE)
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Скасувати")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def mark_stale(self):
        self._save.setEnabled(False)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None or not entry.isEnabled():
            return False
        entry.setFocus()
        return entry.hasFocus()

    def _submit(self) -> None:
        self._on_submit(self._form.submission({
            key: entry.text()
            for key, entry in self._entries.items()
        }))

    @staticmethod
    def _validate(form: PeriodForm) -> None:
        keys = [
            field.key
            for group in form.groups
            for field in group.fields
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Period form contains duplicate field keys")
        if any(
            group.can_edit != any(field.editable for field in group.fields)
            and not (form.context is not None and form.context.household_id is not None and not group.fields)
            for group in form.groups
        ):
            raise ValueError("Period form contains inconsistent group editability")
