from collections.abc import Callable

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import (
    BilledForm,
    PaymentForm,
    SubmitBilled,
    SubmitPayment,
)
from core.payments import PaymentAmountChoice


class QtBilledForm(QDialog):
    def __init__(
        self,
        form: BilledForm,
        on_submit: Callable[[SubmitBilled], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._form = form
        self._on_submit = on_submit
        self.setWindowTitle(f"Нарахування — {form.utility_title}")
        layout = QVBoxLayout(self)
        unit = f" ({form.amount.unit})" if form.amount.unit else ""
        layout.addWidget(QLabel(f"{form.amount.label}{unit}:"))
        self._amount = QLineEdit(
            "" if form.amount.initial is None else str(form.amount.initial)
        )
        self._amount.setObjectName(form.amount.key)
        self._amount.setEnabled(form.amount.editable)
        if form.amount.lock_reason:
            self._amount.setToolTip(form.amount.lock_reason)
        layout.addWidget(self._amount)
        buttons = QDialogButtonBox()
        save = buttons.addButton(
            "Зберегти",
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        save.setObjectName("billed-submit")
        save.setProperty("role", "primary")
        save.setEnabled(form.amount.editable)
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Скасувати")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def focus_amount(self) -> bool:
        if not self._amount.isEnabled():
            return False
        self._amount.setFocus()
        return self._amount.hasFocus()

    def _submit(self) -> None:
        self._on_submit(self._form.submission(self._amount.text()))


class QtPaymentForm(QDialog):
    def __init__(
        self,
        form: PaymentForm,
        on_submit: Callable[[SubmitPayment], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._validate(form)
        self._form = form
        self._on_submit = on_submit
        self._options: dict[PaymentAmountChoice, QRadioButton] = {}
        self.setWindowTitle(f"Сплатити — {form.utility_title}")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Виберіть суму для оплати:"))
        group = QButtonGroup(self)
        for option in form.options:
            button = QRadioButton(option.label)
            button.setProperty("choice", option.choice.value)
            button.setEnabled(option.available)
            button.setChecked(option.selected)
            group.addButton(button)
            layout.addWidget(button)
            self._options[option.choice] = button
        for button in self._options.values():
            button.toggled.connect(
                lambda _checked=False: self._sync_custom_amount()
            )
        self._custom = QLineEdit(
            ""
            if form.custom_amount.initial is None
            else str(form.custom_amount.initial)
        )
        self._custom.setObjectName(form.custom_amount.key)
        self._custom.setPlaceholderText("Введіть суму...")
        if form.custom_amount.lock_reason:
            self._custom.setToolTip(form.custom_amount.lock_reason)
        layout.addWidget(self._custom)
        self._sync_custom_amount()
        buttons = QDialogButtonBox()
        confirm = buttons.addButton(
            "Підтвердити оплату",
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        confirm.setObjectName("payment-submit")
        confirm.setProperty("role", "primary")
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Скасувати")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def focus_custom_amount(self) -> bool:
        if not self._custom.isEnabled():
            return False
        self._custom.setFocus()
        return self._custom.hasFocus()

    def _selected_option(self):
        return next(
            option for option in self._form.options
            if self._options[option.choice].isChecked()
        )

    def _sync_custom_amount(self) -> None:
        selected = self._selected_option()
        self._custom.setEnabled(
            selected.enables_custom_amount
            and self._form.custom_amount.editable
        )

    def _submit(self) -> None:
        selected = self._selected_option()
        self._on_submit(self._form.submission(
            selected.choice,
            self._custom.text(),
        ))

    @staticmethod
    def _validate(form: PaymentForm) -> None:
        choices = [option.choice for option in form.options]
        if len(choices) != len(set(choices)):
            raise ValueError("Payment form contains duplicate choices")
        if any(
            option.enables_custom_amount
            != (option.choice is PaymentAmountChoice.CUSTOM)
            for option in form.options
        ):
            raise ValueError(
                "Only the custom payment choice may enable custom amount"
            )
        if any(
            option.available
            and option.choice is not PaymentAmountChoice.CUSTOM
            and option.amount is None
            for option in form.options
        ):
            raise ValueError(
                "Available fixed payment choices must have an amount"
            )
        selected = [option for option in form.options if option.selected]
        if len(selected) != 1 or not selected[0].available:
            raise ValueError(
                "Payment form must have one available selected choice"
            )
