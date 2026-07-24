# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    BilledForm,
    DecimalField,
    PaymentChoiceOption,
    PaymentForm,
)
from core.payments import PaymentAmountChoice
from ui.billing_forms import GtkBilledForm, GtkPaymentForm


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


def payment_form():
    return PaymentForm(
        period="2026-06",
        service_key="gas",
        utility_title="Газ",
        options=(
            PaymentChoiceOption(
                PaymentAmountChoice.OUTSTANDING,
                "Залишок боргу",
                None,
                False,
                False,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.CALCULATED,
                "Розрахована",
                Decimal("295.30"),
                True,
                True,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.BILLED,
                "Нарахована",
                Decimal("280.00"),
                True,
                False,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.CUSTOM,
                "Інша сума",
                None,
                True,
                False,
                True,
            ),
        ),
        custom_amount=DecimalField(
            "payment.custom_amount",
            "Інша сума",
            "грн",
            None,
            True,
            True,
        ),
    )


class GtkBilledFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.cancel_count = 0
        form = BilledForm(
            "2026-06",
            "water",
            "Водоканал",
            DecimalField(
                "billed.amount",
                "Сума, нарахована компанією",
                "грн",
                Decimal("210.75"),
                True,
                True,
            ),
        )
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
            BilledForm(
                "2026-06",
                "water",
                "Водоканал",
                DecimalField(
                    "billed.amount",
                    "Нараховано",
                    "грн",
                    Decimal("10"),
                    True,
                    False,
                    "Заблоковано",
                ),
            ),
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

        options[3].set_active(True)
        self.assertTrue(custom.get_sensitive())
        self.assertFalse(options[1].get_active())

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
