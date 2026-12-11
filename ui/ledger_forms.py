# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    PaymentCancellationForm,
    SubmitPaymentCancellation,
)
from ui.form_style import FormPage, entry_row


class GtkPaymentCancellationForm:
    """GTK adapter for selecting and reversing an immutable payment."""

    def __init__(
        self,
        form: PaymentCancellationForm,
        on_submit: Callable[[SubmitPaymentCancellation], None],
        on_cancel: Callable[[], None],
    ):
        ids = [payment.id for payment in form.payments]
        if not ids:
            raise ValueError("Payment cancellation form is empty")
        if len(ids) != len(set(ids)):
            raise ValueError("Payment cancellation form has duplicate IDs")

        self._form = form
        self._on_submit = on_submit
        self._payment_buttons = {}
        self._page = FormPage('Коригування та платежі', modal=True)
        self._root = self._page.body
        self._fields = self._page.add_section()

        first = None
        for payment in form.payments:
            label = f"{payment.amount:.2f} грн"
            if payment.paid_date:
                label += f" — {payment.paid_date}"
            button = Gtk.CheckButton(label=label)
            if first is None:
                first = button
                button.set_active(True)
            else:
                button.set_group(first)
            self._payment_buttons[payment.id] = button
            self._fields.add(button)

        self._reason = entry_row(self._fields, "Причина скасування")

        buttons = self._page.add_actions()
        confirm = Gtk.Button(label="Скасувати оплату")
        confirm.add_css_class("destructive-action")
        confirm.add_css_class("btn-warning")
        confirm.add_css_class("form-native-action")
        confirm.connect("clicked", self._submit)
        close = Gtk.Button(label="Назад")
        close.add_css_class("btn-secondary")
        close.add_css_class("form-native-action")
        close.connect("clicked", lambda _button: on_cancel())
        close.set_halign(Gtk.Align.END)
        buttons.append(close)
        confirm.set_halign(Gtk.Align.END)
        buttons.append(confirm)

    @property
    def widget(self):
        return self._page.widget

    def focus_reason(self) -> bool:
        return bool(self._reason.grab_focus())

    def _submit(self, _button):
        payment_id = next(
            key for key, button in self._payment_buttons.items()
            if button.get_active()
        )
        self._on_submit(self._form.submission(
            payment_id,
            self._reason.get_text(),
        ))
