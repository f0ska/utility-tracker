import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLineEdit, QPushButton, QRadioButton

from application.desktop.contract import PaymentChoiceOption, PaymentForm
from core.payments import PaymentAmountChoice
from qt_ui.billing_forms import QtBilledForm, QtPaymentForm
from qt_ui.bootstrap import create_qt_application
from tests.parity.billing_form_cases import billed_form, payment_form


class QtBilledFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-billed-form-test"])

    def test_raw_submission_focus_and_locked_state(self):
        submissions = []
        dialog = QtBilledForm(billed_form(), submissions.append, lambda: None)
        dialog.show()
        self.application.processEvents()
        amount = dialog.findChild(QLineEdit, "billed.amount")
        submit = dialog.findChild(QPushButton, "billed-submit")
        assert amount is not None and submit is not None
        self.assertEqual("210.75", amount.text())
        amount.setText(" 200,10 ")
        self.assertTrue(dialog.focus_amount())
        submit.click()
        self.assertEqual(" 200,10 ", submissions[0].amount)
        self.assertEqual("2026-06", submissions[0].period)
        self.assertEqual("water", submissions[0].service_key)
        dialog.close()

        locked = QtBilledForm(billed_form(False), submissions.append, lambda: None)
        locked_amount = locked.findChild(QLineEdit, "billed.amount")
        locked_submit = locked.findChild(QPushButton, "billed-submit")
        assert locked_amount is not None and locked_submit is not None
        self.assertFalse(locked_amount.isEnabled())
        self.assertEqual("Заблоковано", locked_amount.toolTip())
        self.assertFalse(locked_submit.isEnabled())
        self.assertFalse(locked.focus_amount())
        locked.close()


class QtPaymentFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-payment-form-test"])

    def setUp(self):
        self.submissions = []
        self.dialog = QtPaymentForm(
            payment_form(),
            self.submissions.append,
            lambda: None,
        )
        self.dialog.show()
        self.application.processEvents()

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.application.processEvents()

    def test_availability_custom_state_focus_and_raw_submission(self):
        options = self.dialog.findChildren(QRadioButton)
        by_choice = {
            button.property("choice"): button for button in options
        }
        custom = self.dialog.findChild(
            QLineEdit, "payment.custom_amount"
        )
        assert custom is not None
        self.assertFalse(
            by_choice[PaymentAmountChoice.OUTSTANDING.value].isEnabled()
        )
        self.assertTrue(
            by_choice[PaymentAmountChoice.CALCULATED.value].isChecked()
        )
        self.assertFalse(custom.isVisible())

        by_choice[PaymentAmountChoice.CUSTOM.value].click()
        self.assertTrue(custom.isVisible())
        custom.setText(" 123,45 ")
        self.assertTrue(self.dialog.focus_custom_amount())
        submit = self.dialog.findChild(QPushButton, "payment-submit")
        assert submit is not None
        submit.click()
        command = self.submissions[0]
        self.assertIs(PaymentAmountChoice.CUSTOM, command.choice)
        self.assertEqual(" 123,45 ", command.custom_amount)

    def test_non_custom_submission_keeps_selected_choice(self):
        billed = next(
            button for button in self.dialog.findChildren(QRadioButton)
            if button.property("choice") == PaymentAmountChoice.BILLED.value
        )
        billed.click()
        submit = self.dialog.findChild(QPushButton, "payment-submit")
        assert submit is not None
        submit.click()
        self.assertIs(
            PaymentAmountChoice.BILLED,
            self.submissions[0].choice,
        )

    def test_invalid_models_fail_before_render(self):
        form = payment_form()
        duplicate = PaymentForm(
            form.period,
            form.service_key,
            form.utility_title,
            (form.options[1], form.options[1]),
            form.custom_amount,
        )
        with self.assertRaisesRegex(ValueError, "duplicate choices"):
            QtPaymentForm(duplicate, self.submissions.append, lambda: None)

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
            QtPaymentForm(unselected, self.submissions.append, lambda: None)


if __name__ == "__main__":
    unittest.main()
