from collections.abc import Callable

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from application.desktop_contract import (
    BalanceAdjustmentForm,
    BalanceAdjustmentKind,
    PaymentCancellationForm,
    SubmitBalanceAdjustment,
    SubmitBalanceAdjustmentCancellation,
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


class QtBalanceAdjustmentForm(QDialog):
    def __init__(
        self,
        form: BalanceAdjustmentForm,
        on_submit: Callable[[SubmitBalanceAdjustment], None],
        on_reverse: Callable[[int | str], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        ids = [adjustment.id for adjustment in form.adjustments]
        if len(ids) != len(set(ids)):
            raise ValueError("Balance adjustment form has duplicate IDs")
        if not form.account_key.strip():
            raise ValueError("Balance adjustment form has an empty account key")
        self._form = form
        self._on_submit = on_submit
        self.setWindowTitle(f"Коригування балансу — {form.account_title}")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"Поточний баланс: {form.current_balance:.2f} грн"
        ))
        self._period = QLineEdit(form.effective_period)
        self._period.setObjectName("balance_adjustment.period")
        self._period.setPlaceholderText("Період РРРР-ММ")
        layout.addWidget(self._period)
        self._credit = QRadioButton("Переплата")
        self._credit.setProperty("kind", BalanceAdjustmentKind.CREDIT.value)
        self._debt = QRadioButton("Борг")
        self._debt.setProperty("kind", BalanceAdjustmentKind.DEBT.value)
        kinds = QButtonGroup(self)
        kinds.addButton(self._credit)
        kinds.addButton(self._debt)
        self._credit.setChecked(True)
        layout.addWidget(self._credit)
        layout.addWidget(self._debt)
        self._amount = QLineEdit()
        self._amount.setObjectName("balance_adjustment.amount")
        self._amount.setPlaceholderText("Сума, грн")
        layout.addWidget(self._amount)
        self._reason = QLineEdit()
        self._reason.setObjectName("balance_adjustment.reason")
        self._reason.setPlaceholderText("Причина коригування")
        layout.addWidget(self._reason)
        if form.adjustments:
            layout.addWidget(QLabel("Активні коригування:"))
        for adjustment in form.adjustments:
            row = QHBoxLayout()
            row.addWidget(QLabel(
                f"{adjustment.period}: {adjustment.amount:+.2f} грн — "
                f"{adjustment.reason}"
            ), 1)
            reverse = QPushButton("Скасувати")
            reverse.setProperty("adjustmentId", adjustment.id)
            reverse.clicked.connect(
                lambda _checked=False, selected=adjustment.id:
                    on_reverse(selected)
            )
            row.addWidget(reverse)
            layout.addLayout(row)
        buttons = QDialogButtonBox()
        save = buttons.addButton(
            "Зберегти коригування",
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        save.setObjectName("adjustment-submit")
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Скасувати")
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def focus_field(self, key: str) -> bool:
        fields = {
            "balance_adjustment.period": self._period,
            "balance_adjustment.amount": self._amount,
            "balance_adjustment.reason": self._reason,
        }
        field = fields.get(key)
        if field is None:
            return False
        field.setFocus()
        return field.hasFocus()

    def _submit(self) -> None:
        kind = (
            BalanceAdjustmentKind.CREDIT.value
            if self._credit.isChecked()
            else BalanceAdjustmentKind.DEBT.value
        )
        self._on_submit(self._form.submission(
            kind,
            self._amount.text(),
            self._reason.text(),
            self._period.text(),
        ))


class QtBalanceAdjustmentCancellationForm(QDialog):
    def __init__(
        self,
        form: BalanceAdjustmentForm,
        adjustment_id: int | str,
        on_submit: Callable[
            [SubmitBalanceAdjustmentCancellation],
            None,
        ],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        if adjustment_id not in {
            adjustment.id for adjustment in form.adjustments
        }:
            raise ValueError("Balance adjustment is not in the form")
        self._form = form
        self._adjustment_id = adjustment_id
        self._on_submit = on_submit
        self.setWindowTitle("Скасувати коригування балансу")
        layout = QVBoxLayout(self)
        self._reason = QLineEdit()
        self._reason.setObjectName(
            "balance_adjustment.cancellation_reason"
        )
        self._reason.setPlaceholderText("Причина скасування")
        layout.addWidget(self._reason)
        confirm = QPushButton("Скасувати коригування")
        confirm.setObjectName("adjustment-cancellation-submit")
        confirm.clicked.connect(lambda _checked=False: self._submit())
        layout.addWidget(confirm)

    def focus_reason(self) -> bool:
        self._reason.setFocus()
        return self._reason.hasFocus()

    def _submit(self) -> None:
        self._on_submit(self._form.cancellation(
            self._adjustment_id,
            self._reason.text(),
        ))
