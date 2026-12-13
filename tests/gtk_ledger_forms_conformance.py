# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkX11", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import (
    PaymentCancellationForm,
)
from gtk_ui.ledger_forms import (
    GtkPaymentCancellationForm,
)
from tests.parity.ledger_form_cases import (
    payment_cancellation_form,
)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def entries(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Entry)
    ]


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def buttons(widget, label):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
        and child.get_label() == label
    ]


def checks(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.CheckButton)
    ]


class GtkPaymentCancellationConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.cancel_count = 0
        self.form = GtkPaymentCancellationForm(
            payment_cancellation_form(),
            self.submissions.append,
            self._cancel,
        )
        self.window = Gtk.Window()
        self.window.set_child(self.form.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def _cancel(self):
        self.cancel_count += 1

    def test_payment_selection_reason_and_cancel_callbacks(self):
        options = checks(self.form.widget)
        self.assertEqual(
            ["100.00 грн — 2026-06-10", "50.25 грн"],
            [option.get_label() for option in options],
        )
        self.assertTrue(options[0].get_active())
        options[1].set_active(True)
        reason = entries(self.form.widget)[0]
        reason.set_text(" Помилкова оплата ")

        buttons(
            self.form.widget,
            "Скасувати оплату",
        )[0].emit("clicked")

        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertEqual("gas", command.service_key)
        self.assertEqual(12, command.payment_id)
        self.assertEqual(" Помилкова оплата ", command.reason)

        buttons(self.form.widget, "Назад")[0].emit("clicked")
        self.assertEqual(1, self.cancel_count)

        self.assertTrue(self.form.focus_reason())
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(
            self.window.get_focus().is_ancestor(reason)
        )

    def test_empty_and_duplicate_payment_models_fail_fast(self):
        form = payment_cancellation_form()
        with self.assertRaisesRegex(ValueError, "form is empty"):
            GtkPaymentCancellationForm(
                PaymentCancellationForm(
                    form.period,
                    form.service_key,
                    form.utility_title,
                    (),
                ),
                self.submissions.append,
                self._cancel,
            )
        with self.assertRaisesRegex(ValueError, "duplicate IDs"):
            GtkPaymentCancellationForm(
                PaymentCancellationForm(
                    form.period,
                    form.service_key,
                    form.utility_title,
                    (form.payments[0], form.payments[0]),
                ),
                self.submissions.append,
                self._cancel,
            )

    def test_payment_cancellation_modal_uses_shared_gutters_and_action_spacing(self):
        self.assertEqual(20, self.form._page.body.get_margin_start())
        self.assertEqual(20, self.form._page.body.get_margin_end())
        actions = next(
            child for child in descendants(self.form.widget)
            if child.has_css_class("form-actions") and buttons(child, "Скасувати оплату")
        )
        self.assertGreaterEqual(actions.get_margin_top(), 16)


if __name__ == "__main__":
    unittest.main()
