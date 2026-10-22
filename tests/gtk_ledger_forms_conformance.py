# pyright: reportMissingImports=false

import io
import subprocess
import time
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkX11", "4.0")
from gi.repository import Gdk, GdkX11, GLib, Gtk
from PIL import Image

from application.desktop_contract import (
    BalanceAdjustmentForm,
    PaymentCancellationForm,
)
from tests.parity.ledger_form_cases import (
    balance_adjustment_form,
    payment_cancellation_form,
)
from ui.form_style import action
from ui.ledger_forms import (
    GtkBalanceAdjustmentCancellationForm,
    GtkBalanceAdjustmentForm,
    GtkPaymentCancellationForm,
)
from ui.styles import install_application_styles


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


class GtkBalanceAdjustmentConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.reversals = []
        self.cancel_count = 0
        self.form = GtkBalanceAdjustmentForm(
            balance_adjustment_form(),
            self.submissions.append,
            self._cancel,
            self.reversals.append,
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

    def test_balance_history_and_reversal_ids_render_exactly(self):
        text = {label.get_text() for label in labels(self.form.widget)}
        self.assertTrue({
            "Поточний баланс: 56.20 грн",
            "Активні коригування:",
            "2026-01: +100.00 грн — Початкова переплата",
            "2026-02: -20.00 грн — Уточнення боргу",
        }.issubset(text))

        reverse = buttons(self.form.widget, "Скасувати")
        # Locate the actual history actions by caption before inspecting roles.
        self.assertEqual(3, len(reverse))
        for button in reverse[:2]:
            self.assertTrue(button.has_css_class("btn-warning"))
            self.assertTrue(button.has_css_class("destructive-action"))
        install_application_styles(Gdk.Display.get_default())
        reference = action(
            self.form._page.add_actions(), "Скасувати", lambda: None, "btn-warning",
        )
        self.window.set_default_size(1000, 800)
        self.window.set_focus(None)
        for _ in range(35):
            while GLib.MainContext.default().iteration(False):
                pass
            time.sleep(.005)
        raw = subprocess.check_output([
            "import", "-window",
            str(GdkX11.X11Surface.get_xid(self.window.get_surface())), "png:-",
        ])
        image = Image.open(io.BytesIO(raw)).convert("RGB")

        def appearance(button):
            ok, rect = button.compute_bounds(self.window)
            self.assertTrue(ok)
            x, y, width, height = map(round, (
                rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height(),
            ))
            self.assertGreater(width, 0)
            self.assertGreater(height, 0)
            return (
                width, height, button.get_child().get_height(),
                button.get_style_context().get_color().to_string(),
                image.getpixel((x + width // 2, y + 5)),
            )

        expected = appearance(reference)
        for button in reverse[:2]:
            self.assertEqual(expected, appearance(button))
        reverse[0].emit("clicked")
        reverse[1].emit("clicked")
        self.assertEqual([21, 22], self.reversals)

    def test_debt_submission_preserves_raw_fields_and_account(self):
        form_entries = entries(self.form.widget)
        form_entries[0].set_text("2026-07")
        form_entries[1].set_text(" 30,50 ")
        captions = [label for label in labels(self.form.widget)
                    if label.get_mnemonic_widget() is form_entries[2]]
        self.assertEqual(["Причина коригування"], [label.get_text() for label in captions])
        form_entries[2].set_text(" Корекція ")
        checks(self.form.widget)[1].set_active(True)

        buttons(
            self.form.widget,
            "Зберегти коригування",
        )[0].emit("clicked")

        command = self.submissions[0]
        self.assertEqual("waste", command.account_key)
        self.assertEqual("2026-07", command.effective_period)
        self.assertEqual("debt", command.kind)
        self.assertEqual(" 30,50 ", command.amount)
        self.assertEqual(" Корекція ", command.reason)

    def test_default_credit_keeps_an_explicitly_blank_period(self):
        form_entries = entries(self.form.widget)
        form_entries[0].set_text("")
        form_entries[1].set_text("10")
        form_entries[2].set_text("Переплата")

        buttons(
            self.form.widget,
            "Зберегти коригування",
        )[0].emit("clicked")

        command = self.submissions[0]
        self.assertEqual("", command.effective_period)
        self.assertEqual("credit", command.kind)

    def test_validation_focus_and_cancel_contract(self):
        form_entries = entries(self.form.widget)
        for key, index in (
            ("balance_adjustment.period", 0),
            ("balance_adjustment.amount", 1),
            ("balance_adjustment.reason", 2),
        ):
            self.assertTrue(self.form.focus_field(key))
            while GLib.MainContext.default().iteration(False):
                pass
            self.assertTrue(
                self.window.get_focus().is_ancestor(form_entries[index])
            )
        self.assertFalse(self.form.focus_field("unknown"))

        buttons(self.form.widget, "Скасувати")[-1].emit("clicked")
        self.assertEqual(1, self.cancel_count)

    def test_invalid_adjustment_models_fail_fast(self):
        form = balance_adjustment_form()
        with self.assertRaisesRegex(ValueError, "duplicate IDs"):
            GtkBalanceAdjustmentForm(
                BalanceAdjustmentForm(
                    form.account_key,
                    form.account_title,
                    form.current_balance,
                    form.effective_period,
                    (form.adjustments[0], form.adjustments[0]),
                ),
                self.submissions.append,
                self._cancel,
                self.reversals.append,
            )
        with self.assertRaisesRegex(ValueError, "empty account key"):
            GtkBalanceAdjustmentForm(
                BalanceAdjustmentForm(
                    " ",
                    form.account_title,
                    form.current_balance,
                    form.effective_period,
                    (),
                ),
                self.submissions.append,
                self._cancel,
                self.reversals.append,
            )


class GtkAdjustmentCancellationConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def test_cancellation_preserves_adjustment_id_and_raw_reason(self):
        submissions = []
        form = GtkBalanceAdjustmentCancellationForm(
            balance_adjustment_form(),
            22,
            submissions.append,
        )
        reason = entries(form.widget)[0]
        reason.set_text(" Дублікат ")
        window = Gtk.Window()
        window.set_child(form.widget)
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(form.focus_reason())
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(window.get_focus().is_ancestor(reason))

        buttons(
            form.widget,
            "Скасувати коригування",
        )[0].emit("clicked")

        command = submissions[0]
        self.assertEqual("waste", command.account_key)
        self.assertEqual(22, command.adjustment_id)
        self.assertEqual(" Дублікат ", command.reason)
        window.destroy()

    def test_unknown_adjustment_id_fails_before_render(self):
        with self.assertRaisesRegex(
            ValueError,
            "not in the form",
        ):
            GtkBalanceAdjustmentCancellationForm(
                balance_adjustment_form(),
                999,
                lambda _command: None,
            )


if __name__ == "__main__":
    unittest.main()
