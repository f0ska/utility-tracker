import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton

from application.desktop_contract import AccountForm, TextField
from qt_ui.accounts import QtAccounts
from qt_ui.bootstrap import create_qt_application
from tests.parity.settings_form_cases import account_form


class StubWorkflow:
    def __init__(self):
        self.form = account_form()

    def account_form(self):
        return self.form


class Callbacks:
    def __init__(self):
        self.commands = []
        self.adjustments = []

    def submit_account_form(self, command):
        self.commands.append(command)

    def open_balance_adjustment(self, account_key):
        self.adjustments.append(account_key)


class QtAccountsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-accounts-test"])

    def setUp(self):
        self.workflow = StubWorkflow()
        self.callbacks = Callbacks()
        self.accounts = QtAccounts(self.workflow, self.callbacks)
        self.accounts.refresh()
        self.accounts.widget.show()
        self.application.processEvents()

    def tearDown(self):
        self.accounts.widget.close()
        self.accounts.widget.deleteLater()
        self.application.processEvents()

    def test_render_exact_callbacks_raw_submission_and_focus(self):
        labels = {
            label.text()
            for label in self.accounts.widget.findChildren(QLabel)
        }
        self.assertIn(
            "Газ (Розподіл) (Особовий рахунок):",
            labels,
        )
        supply = self.accounts.widget.findChild(
            QLineEdit, "account.gas_supply"
        )
        distribution = self.accounts.widget.findChild(
            QLineEdit, "account.gas_distribution"
        )
        assert supply is not None and distribution is not None
        supply.setText(" NEW-SUPPLY ")
        distribution.setText("NEW-DIST")
        adjustments = [
            button
            for button in self.accounts.widget.findChildren(QPushButton)
            if button.text() == "Скоригувати баланс"
        ]
        for button in adjustments:
            button.click()
        self.assertEqual(
            ["gas_supply", "gas_distribution"],
            self.callbacks.adjustments,
        )
        self.assertTrue(
            self.accounts.focus_field("account.gas_distribution")
        )
        submit = self.accounts.widget.findChild(
            QPushButton, "accounts-submit"
        )
        assert submit is not None
        submit.click()
        command = self.callbacks.commands[0]
        self.assertEqual(" NEW-SUPPLY ", command.values["account.gas_supply"])
        self.assertEqual({
            "account.gas_supply": "SUPPLY-123",
            "account.gas_distribution": "DIST-456",
        }, dict(command.baseline))

    def test_invalid_refresh_keeps_previous_form(self):
        form = account_form()
        self.workflow.form = AccountForm((form.fields[0], form.fields[0]))
        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            self.accounts.refresh()
        self.workflow.form = AccountForm((
            TextField("account.invalid", "Некоректний", "", " "),
        ))
        with self.assertRaisesRegex(ValueError, "empty account key"):
            self.accounts.refresh()
        self.assertIsNotNone(
            self.accounts.widget.findChild(
                QLineEdit, "account.gas_distribution"
            )
        )


if __name__ == "__main__":
    unittest.main()
