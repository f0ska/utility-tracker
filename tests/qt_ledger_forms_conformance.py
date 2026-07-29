import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QRadioButton

from application.desktop_contract import (
    BalanceAdjustmentForm,
    PaymentCancellationForm,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.ledger_forms import (
    QtBalanceAdjustmentCancellationForm,
    QtBalanceAdjustmentForm,
    QtPaymentCancellationForm,
)
from tests.parity.ledger_form_cases import (
    balance_adjustment_form,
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


class QtBalanceAdjustmentConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-adjustment-test"])

    def setUp(self):
        self.submissions = []
        self.reversals = []
        self.dialog = QtBalanceAdjustmentForm(
            balance_adjustment_form(),
            self.submissions.append,
            self.reversals.append,
        )
        self.dialog.show()
        self.application.processEvents()

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.application.processEvents()

    def test_history_reversal_ids_raw_debt_submission_and_focus(self):
        labels = {
            label.text() for label in self.dialog.findChildren(QLabel)
        }
        self.assertTrue({
            "Поточний баланс: 56.20 грн",
            "Активні коригування:",
            "2026-01: +100.00 грн — Початкова переплата",
            "2026-02: -20.00 грн — Уточнення боргу",
        }.issubset(labels))
        reverse = [
            button for button in self.dialog.findChildren(QPushButton)
            if button.property("adjustmentId") is not None
        ]
        for button in reverse:
            button.click()
        self.assertEqual([21, 22], self.reversals)
        period = self.dialog.findChild(
            QLineEdit, "balance_adjustment.period"
        )
        amount = self.dialog.findChild(
            QLineEdit, "balance_adjustment.amount"
        )
        reason = self.dialog.findChild(
            QLineEdit, "balance_adjustment.reason"
        )
        assert period is not None and amount is not None and reason is not None
        period.setText("2026-07")
        amount.setText(" 30,50 ")
        reason.setText(" Корекція ")
        debt = next(
            button for button in self.dialog.findChildren(QRadioButton)
            if button.property("kind") == "debt"
        )
        debt.click()
        self.assertTrue(
            self.dialog.focus_field("balance_adjustment.amount")
        )
        submit = self.dialog.findChild(QPushButton, "adjustment-submit")
        assert submit is not None
        submit.click()
        command = self.submissions[0]
        self.assertEqual("waste", command.account_key)
        self.assertEqual("2026-07", command.effective_period)
        self.assertEqual("debt", command.kind)
        self.assertEqual(" 30,50 ", command.amount)
        self.assertEqual(" Корекція ", command.reason)

    def test_invalid_models_fail_fast(self):
        form = balance_adjustment_form()
        with self.assertRaisesRegex(ValueError, "duplicate IDs"):
            QtBalanceAdjustmentForm(
                BalanceAdjustmentForm(
                    form.account_key,
                    form.account_title,
                    form.current_balance,
                    form.effective_period,
                    (form.adjustments[0], form.adjustments[0]),
                ),
                self.submissions.append,
                self.reversals.append,
            )

    def test_cancellation_keeps_id_raw_reason_and_focus(self):
        submissions = []
        cancellation = QtBalanceAdjustmentCancellationForm(
            balance_adjustment_form(),
            22,
            submissions.append,
        )
        cancellation.show()
        self.application.processEvents()
        reason = cancellation.findChild(
            QLineEdit, "balance_adjustment.cancellation_reason"
        )
        assert reason is not None
        reason.setText(" Дублікат ")
        self.assertTrue(cancellation.focus_reason())
        submit = cancellation.findChild(
            QPushButton, "adjustment-cancellation-submit"
        )
        assert submit is not None
        submit.click()
        self.assertEqual(22, submissions[0].adjustment_id)
        self.assertEqual(" Дублікат ", submissions[0].reason)
        cancellation.close()

        with self.assertRaisesRegex(ValueError, "not in the form"):
            QtBalanceAdjustmentCancellationForm(
                balance_adjustment_form(),
                999,
                submissions.append,
            )


if __name__ == "__main__":
    unittest.main()
