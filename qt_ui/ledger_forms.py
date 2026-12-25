from collections.abc import Callable

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from application.desktop.contract import (
    PaymentCancellationForm,
    SubmitPaymentCancellation,
)


class QtPaymentCancellationForm(QDialog):
    def __init__(
        self,
        form: PaymentCancellationForm,
        on_submit: Callable[[SubmitPaymentCancellation], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        ids = [payment.id for payment in form.payments]
        if not ids:
            raise ValueError("Payment cancellation form is empty")
        if len(ids) != len(set(ids)):
            raise ValueError("Payment cancellation form has duplicate IDs")
        self._form = form
        self._on_submit = on_submit
        self._payments: dict[int | str, QRadioButton] = {}
        self.setWindowTitle(f"Скасувати оплату — {form.utility_title}")
        layout = QVBoxLayout(self)
        group = QButtonGroup(self)
        for index, payment in enumerate(form.payments):
            label = f"{payment.amount:.2f} грн"
            if payment.paid_date:
                label += f" — {payment.paid_date}"
            button = QRadioButton(label)
            button.setProperty("paymentId", payment.id)
            button.setChecked(index == 0)
            group.addButton(button)
            layout.addWidget(button)
            self._payments[payment.id] = button
        self._reason = QLineEdit()
        self._reason.setObjectName("payment_cancellation.reason")
        self._reason.setPlaceholderText("Причина скасування")
        layout.addWidget(self._reason)
        buttons = QDialogButtonBox()
        confirm = buttons.addButton(
            "Скасувати оплату",
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        confirm.setObjectName("payment-cancellation-submit")
        confirm.setProperty("role", "primary")
        back = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        back.setText("Назад")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def focus_reason(self) -> bool:
        self._reason.setFocus()
        return self._reason.hasFocus()

    def _submit(self) -> None:
        payment_id = next(
            key for key, button in self._payments.items()
            if button.isChecked()
        )
        self._on_submit(self._form.submission(
            payment_id,
            self._reason.text(),
        ))
