from collections.abc import Callable

from PySide6.QtWidgets import QButtonGroup, QRadioButton

from application.desktop.contract import (
    BilledForm,
    PaymentForm,
    SubmitBilled,
    SubmitPayment,
)
from core.payments import PaymentAmountChoice
from presentation.entry_forms import (
    BILLED_TITLE,
    CANCEL_CAPTION,
    CONFIRM_PAYMENT_CAPTION,
    CUSTOM_AMOUNT_CAPTION,
    PAYMENT_TITLE,
    SAVE_CAPTION,
    custom_amount_enabled,
    field_caption,
    validate_payment_form,
)
from qt_ui.form_style import FormPage, action_button, entry_row, focus_entry


class QtBilledForm(FormPage):
    """Qt adapter for entering a provider-billed amount."""

    def __init__(
        self,
        form: BilledForm,
        on_submit: Callable[[SubmitBilled], None],
        on_cancel: Callable[[], None],
    ):
        super().__init__(BILLED_TITLE)
        self._form = form
        self._on_submit = on_submit
        self._amount = entry_row(
            self.add_section(), field_caption(form.amount), form.amount.initial,
            editable=form.amount.editable, lock_reason=form.amount.lock_reason,
        )
        self._amount.setObjectName(form.amount.key)
        save = action_button(SAVE_CAPTION, self._submit, "primary")
        save.setObjectName("billed-submit")
        save.setEnabled(form.amount.editable)
        self.add_actions([action_button(CANCEL_CAPTION, on_cancel), save])

    def focus_amount(self) -> bool:
        return focus_entry(self._amount)

    def _submit(self) -> None:
        self._on_submit(self._form.submission(self._amount.text()))


class QtPaymentForm(FormPage):
    """Qt adapter for choosing or entering a payment amount."""

    def __init__(
        self,
        form: PaymentForm,
        on_submit: Callable[[SubmitPayment], None],
        on_cancel: Callable[[], None],
    ):
        validate_payment_form(form)
        super().__init__(PAYMENT_TITLE)
        self._form = form
        self._on_submit = on_submit
        self._options: dict[PaymentAmountChoice, QRadioButton] = {}
        group = QButtonGroup(self)
        choices = self.add_section()
        for option in form.options:
            button = QRadioButton(option.label)
            button.setProperty("role", "choice")
            button.setProperty("choice", option.choice.value)
            button.setEnabled(option.available)
            button.setChecked(option.selected)
            group.addButton(button)
            choices.add(button)
            self._options[option.choice] = button
        self._custom_section = self.add_section()
        self._custom = entry_row(
            self._custom_section, CUSTOM_AMOUNT_CAPTION, form.custom_amount.initial,
            lock_reason=form.custom_amount.lock_reason,
        )
        self._custom.setObjectName(form.custom_amount.key)
        for button in self._options.values():
            button.toggled.connect(self._sync_custom_amount)
        self._sync_custom_amount()
        confirm = action_button(CONFIRM_PAYMENT_CAPTION, self._submit, "primary")
        confirm.setObjectName("payment-submit")
        self.add_actions([action_button(CANCEL_CAPTION, on_cancel), confirm])

    def focus_custom_amount(self) -> bool:
        return focus_entry(self._custom)

    def _selected_option(self):
        return next(
            option for option in self._form.options
            if self._options[option.choice].isChecked()
        )

    def _sync_custom_amount(self) -> None:
        # While the choice moves, both buttons or neither can be checked.
        if sum(button.isChecked() for button in self._options.values()) != 1:
            return
        selected = self._selected_option()
        self._custom_section.set_visible(selected.enables_custom_amount)
        self._custom.setEnabled(custom_amount_enabled(self._form, selected))

    def _submit(self) -> None:
        self._on_submit(self._form.submission(self._selected_option().choice, self._custom.text()))
