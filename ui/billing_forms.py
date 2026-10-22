# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    BilledForm,
    PaymentForm,
    SubmitBilled,
    SubmitPayment,
)
from core.payments import PaymentAmountChoice
from ui.form_style import FormPage, actions, entry_row


def _buttons(
    primary_label,
    on_primary,
    on_cancel,
    *,
    primary_sensitive=True,
):
    buttons = actions()
    primary = Gtk.Button(label=primary_label)
    primary.add_css_class("btn-primary")
    primary.add_css_class("form-native-action")
    primary.add_css_class("suggested-action")
    primary.set_sensitive(primary_sensitive)
    primary.connect("clicked", on_primary)
    cancel = Gtk.Button(label="Скасувати")
    cancel.add_css_class("btn-secondary")
    cancel.add_css_class("form-native-action")
    cancel.connect("clicked", lambda _button: on_cancel())
    cancel.set_halign(Gtk.Align.END)
    buttons.append(cancel)
    primary.set_halign(Gtk.Align.END)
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
        self._page = FormPage("Сума постачальника", modal=True)
        self._root = self._page.body

        unit = f" ({form.amount.unit})" if form.amount.unit else ""
        self._entry = entry_row(self._page.add_section(), f"{form.amount.label}{unit}",
                                form.amount.initial, editable=form.amount.editable,
                                lock_reason=form.amount.lock_reason)
        self._root.append(_buttons(
            "Зберегти",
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
        selected = [
            option for option in form.options
            if option.selected
        ]
        if len(selected) != 1 or not selected[0].available:
            raise ValueError(
                "Payment form must have one available selected choice"
            )

        self._page = FormPage("Оплата", modal=True)
        self._root = self._page.body
        options_group = self._page.add_section("Виберіть суму для оплати")
        title = Gtk.Label(label="Виберіть суму для оплати:")
        title.add_css_class("card-title")
        self._root.append(title)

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

        self._custom_entry = entry_row(self._page.add_section(), 'Власна сума (грн)',
                                       form.custom_amount.initial,
                                       lock_reason=form.custom_amount.lock_reason)
        self._sync_custom_entry()
        self._root.append(_buttons(
            "Підтвердити оплату",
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
        self._custom_entry.set_sensitive(
            selected.enables_custom_amount
            and self._form.custom_amount.editable
        )

    def _submit(self, _button):
        selected = self._selected_option()
        self._on_submit(self._form.submission(
            selected.choice,
            self._custom_entry.get_text(),
        ))
