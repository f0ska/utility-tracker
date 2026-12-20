# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import (
    PaymentChoiceOption,
    PaymentForm,
)
from core.payments import PaymentAmountChoice
from gtk_ui.billing_forms import GtkBilledForm, GtkPaymentForm
from tests.parity.billing_form_cases import billed_form, payment_form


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


class GtkBilledFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.cancel_count = 0
        form = billed_form()
        self.billed = GtkBilledForm(
            form,
            self.submissions.append,
            self._cancel,
        )
        self.window = Gtk.Window()
        self.window.set_child(self.billed.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def _cancel(self):
        self.cancel_count += 1

    def test_billed_form_renders_and_submits_raw_amount(self):
        amount = entries(self.billed.widget)[0]
        self.assertEqual("210.75", amount.get_text())
        amount.set_text(" 200,10 ")

        buttons(self.billed.widget, "Зберегти")[0].emit("clicked")

        self.assertEqual(1, len(self.submissions))
        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertEqual("water", command.service_key)
        self.assertEqual(" 200,10 ", command.amount)

    def test_billed_cancel_and_focus_contract(self):
        buttons(self.billed.widget, "Скасувати")[0].emit("clicked")
        self.assertEqual(1, self.cancel_count)
        self.assertTrue(
            buttons(self.billed.widget, "Зберегти")[0]
            .has_css_class("btn-primary")
        )
        self.assertTrue(self.billed.focus_amount())
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(
            self.window.get_focus().is_ancestor(
                entries(self.billed.widget)[0]
            )
        )

    def test_locked_billed_amount_disables_submission(self):
        locked = GtkBilledForm(
            billed_form(False),
            self.submissions.append,
            self._cancel,
        )

        self.assertFalse(entries(locked.widget)[0].get_sensitive())
        self.assertEqual(
            "Заблоковано",
            entries(locked.widget)[0].get_tooltip_text(),
        )
        self.assertFalse(
            buttons(locked.widget, "Зберегти")[0].get_sensitive()
        )

    def test_billed_modal_uses_the_shared_outer_and_action_rhythm(self):
        """The simple billed dialog must follow the same modal spacing contract."""
        self.assertEqual(20, self.billed._page.body.get_margin_start())
        self.assertEqual(20, self.billed._page.body.get_margin_end())
        actions = next(
            child for child in descendants(self.billed.widget)
            if child.has_css_class("form-actions") and buttons(child, "Зберегти")
        )
        self.assertGreaterEqual(actions.get_margin_top(), 16)


class GtkPaymentFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.cancel_count = 0
        self.payment = GtkPaymentForm(
            payment_form(),
            self.submissions.append,
            self._cancel,
        )
        self.window = Gtk.Window()
        self.window.set_child(self.payment.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def _cancel(self):
        self.cancel_count += 1

    def test_options_availability_selection_and_custom_state(self):
        options = checks(self.payment.widget)
        custom = entries(self.payment.widget)[0]
        self.assertFalse(options[0].get_sensitive())
        self.assertTrue(options[1].get_active())
        self.assertFalse(custom.get_sensitive())
        self.assertFalse(custom.get_mapped())

        options[3].set_active(True)
        self.assertTrue(custom.get_sensitive())
        self.assertTrue(custom.get_mapped())
        self.assertFalse(options[1].get_active())

    def test_modal_content_changes_keep_allocation_and_allow_scroll(self):
        from gtk_ui.dialogs import ModalWindow
        from tests.gtk_form_style_conformance import settle

        self.window.set_default_size(1024, 700)
        settle()
        payment = GtkPaymentForm(payment_form(), self.submissions.append, self._cancel)
        dialog = ModalWindow("Сплатити", self.window)
        self.addCleanup(dialog.destroy)
        dialog.get_content_area().append(payment.widget)
        dialog.present()
        settle()
        size = dialog.get_width(), dialog.get_height()
        options = checks(payment.widget)
        custom = entries(payment.widget)[0]
        adjustment = payment.widget.get_vadjustment()
        for _ in range(2):
            options[3].set_active(True)
            settle()
            self.assertEqual(size, (dialog.get_width(), dialog.get_height()))
            self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
            self.assertTrue(payment.focus_custom_amount())
            settle()
            self.assertTrue(dialog.get_focus().is_ancestor(custom))
            self.assertGreater(adjustment.get_value(), 0)
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            settle()
            submit, = buttons(payment.widget, "Підтвердити оплату")
            ok, rect = submit.compute_bounds(payment.widget)
            self.assertTrue(ok)
            self.assertGreaterEqual(rect.get_y(), 0)
            self.assertLessEqual(rect.get_y() + rect.get_height(), payment.widget.get_height())
            options[1].grab_focus()
            settle()
            options[1].set_active(True)
            settle()
            self.assertEqual(size, (dialog.get_width(), dialog.get_height()))
            self.assertAlmostEqual(adjustment.get_upper(), adjustment.get_page_size(), delta=1)

    def test_custom_payment_submission_and_focus_keep_raw_value(self):
        options = checks(self.payment.widget)
        custom = entries(self.payment.widget)[0]
        options[3].set_active(True)
        custom.set_text(" 123,45 ")

        self.assertTrue(self.payment.focus_custom_amount())
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(
            self.window.get_focus().is_ancestor(custom)
        )
        buttons(
            self.payment.widget,
            "Підтвердити оплату",
        )[0].emit("clicked")

        self.assertEqual(1, len(self.submissions))
        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertEqual("gas", command.service_key)
        self.assertIs(PaymentAmountChoice.CUSTOM, command.choice)
        self.assertEqual(" 123,45 ", command.custom_amount)

    def test_non_custom_submission_keeps_the_selected_choice(self):
        options = checks(self.payment.widget)
        custom = entries(self.payment.widget)[0]
        options[2].set_active(True)
        custom.set_text("999")

        buttons(
            self.payment.widget,
            "Підтвердити оплату",
        )[0].emit("clicked")

        self.assertIs(
            PaymentAmountChoice.BILLED,
            self.submissions[0].choice,
        )

    def test_cancel_and_primary_button_styles(self):
        buttons(self.payment.widget, "Скасувати")[0].emit("clicked")
        self.assertEqual(1, self.cancel_count)
        self.assertTrue(
            buttons(
                self.payment.widget,
                "Підтвердити оплату",
            )[0].has_css_class("btn-primary")
        )

    def test_invalid_choice_models_fail_before_render(self):
        form = payment_form()
        duplicate = PaymentForm(
            form.period,
            form.service_key,
            form.utility_title,
            (form.options[1], form.options[1]),
            form.custom_amount,
        )
        with self.assertRaisesRegex(ValueError, "duplicate choices"):
            GtkPaymentForm(
                duplicate,
                self.submissions.append,
                self._cancel,
            )

        unselected = PaymentForm(
            form.period,
            form.service_key,
            form.utility_title,
            tuple(
                PaymentChoiceOption(
                    option.choice,
                    option.label,
                    option.amount,
                    option.available,
                    False,
                    option.enables_custom_amount,
                )
                for option in form.options
            ),
            form.custom_amount,
        )
        with self.assertRaisesRegex(ValueError, "one available selected"):
            GtkPaymentForm(
                unselected,
                self.submissions.append,
                self._cancel,
            )

        wrong_custom_owner = PaymentForm(
            form.period,
            form.service_key,
            form.utility_title,
            tuple(
                PaymentChoiceOption(
                    option.choice,
                    option.label,
                    option.amount,
                    option.available,
                    option.selected,
                    option.choice is PaymentAmountChoice.CALCULATED,
                )
                for option in form.options
            ),
            form.custom_amount,
        )
        with self.assertRaisesRegex(
            ValueError,
            "Only the custom payment choice",
        ):
            GtkPaymentForm(
                wrong_custom_owner,
                self.submissions.append,
                self._cancel,
            )

        missing_fixed_amount = PaymentForm(
            form.period,
            form.service_key,
            form.utility_title,
            tuple(
                PaymentChoiceOption(
                    option.choice,
                    option.label,
                    (
                        None
                        if option.choice is PaymentAmountChoice.BILLED
                        else option.amount
                    ),
                    option.available,
                    option.selected,
                    option.enables_custom_amount,
                )
                for option in form.options
            ),
            form.custom_amount,
        )
        with self.assertRaisesRegex(
            ValueError,
            "fixed payment choices must have an amount",
        ):
            GtkPaymentForm(
                missing_fixed_amount,
                self.submissions.append,
                self._cancel,
            )


if __name__ == "__main__":
    unittest.main()
