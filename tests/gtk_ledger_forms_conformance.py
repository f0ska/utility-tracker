# pyright: reportMissingImports=false

import unittest
from dataclasses import replace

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
from tests.gtk_form_style_conformance import assert_muted_breadcrumb, settle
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
        self.window = Gtk.Window()
        self.window.set_default_size(310, 360)
        self.form = GtkPaymentCancellationForm(
            payment_cancellation_form(),
            self.submissions.append,
            self.window.destroy,
        )
        self.window.set_child(self.form.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def test_payment_selection_reason_and_submit_callback(self):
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

        self.assertTrue(self.form.focus_reason())
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(
            self.window.get_focus().is_ancestor(reason)
        )

    def test_narrow_heading_back_dismisses_without_submitting(self):
        utility = "Вивезення" * 10 + " & <послуга>"
        form = replace(payment_cancellation_form(), utility_title=utility)
        self.window.set_child(GtkPaymentCancellationForm(
            form, self.submissions.append, self.window.destroy,
        ).widget)
        settle()
        widget = self.window.get_child()
        heading = next(label for label in labels(widget) if label.has_css_class("page-title"))
        self.assertEqual(f"Панель > Скасувати оплату — {utility}", heading.get_text())
        assert_muted_breadcrumb(self, heading, "Панель")
        self.assertGreater(heading.get_layout().get_line_count(), 1)
        self.assertFalse(heading.get_layout().is_ellipsized())
        back_buttons = [button for button in descendants(widget)
                        if isinstance(button, Gtk.Button) and "Назад" in (button.get_label() or "")]
        self.assertEqual(["← Назад"], [button.get_label() for button in back_buttons])
        back = back_buttons[0]
        heading_ok, heading_bounds = heading.compute_bounds(widget)
        back_ok, back_bounds = back.compute_bounds(widget)
        self.assertTrue(heading_ok and back_ok and back.get_mapped())
        self.assertLess(heading_bounds.get_x() + heading_bounds.get_width(), back_bounds.get_x())
        self.assertAlmostEqual(
            heading_bounds.get_y() + heading_bounds.get_height() / 2,
            back_bounds.get_y() + back_bounds.get_height() / 2,
            delta=1,
        )
        self.assertLessEqual(back_bounds.get_x() + back_bounds.get_width(), widget.get_width())
        back.emit("clicked")
        self.assertFalse(self.window.get_visible())
        self.assertEqual([], self.submissions)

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
                self.window.destroy,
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
                self.window.destroy,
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
