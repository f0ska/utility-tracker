# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop.contract import (
    BilledForm,
    PaymentForm,
    SubmitBilled,
    SubmitPayment,
)
from gtk_ui.form_style import FormPage, action_button, actions, entry_row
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


def _buttons(
    primary_label,
    on_primary,
    on_cancel,
    *,
    primary_sensitive=True,
):
    buttons = actions()
    cancel = action_button(CANCEL_CAPTION)
    cancel.connect("clicked", lambda _button: on_cancel())
    buttons.append(cancel)
    primary = action_button(primary_label, "btn-primary")
    primary.set_sensitive(primary_sensitive)
    primary.connect("clicked", on_primary)
    buttons.append(primary)
    return buttons


class GtkBilledForm:
    """GTK adapter for entering a provider-billed amount."""

    def __init__(
        self,
        form: BilledForm,
        on_submit: Callable[[SubmitBilled], None],
        on_cancel: Callable[[], None],
    ):
        self._form = form
        self._on_submit = on_submit
        self._page = FormPage(BILLED_TITLE, modal=True)
        self._root = self._page.body

        self._entry = entry_row(self._page.add_section(), field_caption(form.amount),
                                form.amount.initial, editable=form.amount.editable,
                                lock_reason=form.amount.lock_reason)
        self._root.append(_buttons(
            SAVE_CAPTION,
            self._submit,
            on_cancel,
            primary_sensitive=form.amount.editable,
        ))

    @property
    def widget(self):
        return self._page.widget

    def focus_amount(self) -> bool:
        return bool(self._entry.grab_focus())

    def _submit(self, _button):
        self._on_submit(self._form.submission(self._entry.get_text()))


class GtkPaymentForm:
    """GTK adapter for choosing or entering a payment amount."""

    def __init__(
        self,
        form: PaymentForm,
        on_submit: Callable[[SubmitPayment], None],
        on_cancel: Callable[[], None],
    ):
        self._form = form
        self._on_submit = on_submit
        self._option_buttons = {}

        validate_payment_form(form)
        self._page = FormPage(PAYMENT_TITLE, modal=True)
        self._root = self._page.body
        options_group = self._page.add_section()

        first = None
        for option in form.options:
            button = Gtk.CheckButton(label=option.label)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.set_sensitive(option.available)
            button.set_active(option.selected)
            button.connect(
                "toggled",
                lambda active, model=option:
                    self._option_toggled(active, model),
            )
            options_group.add(button)
            self._option_buttons[option.choice] = button

        self._custom_group = self._page.add_section()
        self._custom_entry = entry_row(self._custom_group, CUSTOM_AMOUNT_CAPTION,
                                       form.custom_amount.initial,
                                       lock_reason=form.custom_amount.lock_reason)
        self._sync_custom_entry()
        self._root.append(_buttons(
            CONFIRM_PAYMENT_CAPTION,
            self._submit,
            on_cancel,
        ))

    @property
    def widget(self):
        return self._page.widget

    def focus_custom_amount(self) -> bool:
        return bool(self._custom_entry.grab_focus())

    def _option_toggled(self, button, _option):
        if button.get_active():
            self._sync_custom_entry()

    def _selected_option(self):
        return next(
            option for option in self._form.options
            if self._option_buttons[option.choice].get_active()
        )

    def _sync_custom_entry(self):
        selected = self._selected_option()
        self._custom_group.set_visible(selected.enables_custom_amount)
        self._custom_entry.set_sensitive(custom_amount_enabled(self._form, selected))

    def _submit(self, _button):
        selected = self._selected_option()
        self._on_submit(self._form.submission(
            selected.choice,
            self._custom_entry.get_text(),
        ))
