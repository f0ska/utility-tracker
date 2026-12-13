import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLineEdit, QPushButton, QRadioButton

from application.desktop.contract import (
    PaymentCancellationForm,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.ledger_forms import (
    QtPaymentCancellationForm,
)
from tests.parity.ledger_form_cases import (
    payment_cancellation_form,
)


class QtPaymentCancellationConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-cancellation-test"])

    def setUp(self):
        self.submissions = []
        self.dialog = QtPaymentCancellationForm(
            payment_cancellation_form(),
            self.submissions.append,
        )
        self.dialog.show()
        self.application.processEvents()

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.application.processEvents()

    def test_selection_reason_focus_and_exact_submission(self):
        options = self.dialog.findChildren(QRadioButton)
        self.assertEqual(
            ["100.00 грн — 2026-06-10", "50.25 грн"],
            [option.text() for option in options],
        )
        self.assertTrue(options[0].isChecked())
        options[1].click()
        reason = self.dialog.findChild(
            QLineEdit, "payment_cancellation.reason"
        )
        assert reason is not None
        reason.setText(" Помилкова оплата ")
        self.assertTrue(self.dialog.focus_reason())
        submit = self.dialog.findChild(
            QPushButton, "payment-cancellation-submit"
        )
        assert submit is not None
        submit.click()
        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertEqual("gas", command.service_key)
        self.assertEqual(12, command.payment_id)
        self.assertEqual(" Помилкова оплата ", command.reason)

    def test_empty_and_duplicate_models_fail_fast(self):
        form = payment_cancellation_form()
        with self.assertRaisesRegex(ValueError, "form is empty"):
            QtPaymentCancellationForm(
                PaymentCancellationForm(
                    form.period,
                    form.service_key,
                    form.utility_title,
                    (),
                ),
                self.submissions.append,
            )
        with self.assertRaisesRegex(ValueError, "duplicate IDs"):
            QtPaymentCancellationForm(
                PaymentCancellationForm(
                    form.period,
                    form.service_key,
                    form.utility_title,
                    (form.payments[0], form.payments[0]),
                ),
                self.submissions.append,
            )


if __name__ == "__main__":
    unittest.main()
