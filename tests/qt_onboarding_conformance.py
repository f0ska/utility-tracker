import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from adapters.onboarding_sqlite import OnboardingPersistenceError
from application.onboarding import HouseholdOnboardingWorkflow
from qt_ui.onboarding import QtInitialConfiguration


class QtInitialConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication(["onboarding-test"])

    def test_typed_persistence_failure_retains_the_household_form(self):
        class FailingPublisher:
            def complete(self, command, registry):
                raise OnboardingPersistenceError('тимчасова помилка')

        cancelled = []
        widget = QtInitialConfiguration(
            HouseholdOnboardingWorkflow(FailingPublisher()),
            lambda: self.fail('An unpublished household completed'),
            lambda: cancelled.append(True),
        )
        self.addCleanup(widget.close)
        widget.name.setText('Synthetic household')
        widget.month.setText('2026-06')
        widget.add_buttons['gas'].click()
        _, title, account, rates, *_ = widget.rows[0]
        title.setText('Gas')
        account.setText('42')
        rates['usage'].setText('4')
        widget.complete.click()
        self.assertEqual('тимчасова помилка', widget.error.text())
        self.assertEqual('Synthetic household', widget.name.text())
        self.assertEqual('42', account.text())
        self.assertEqual('4', rates['usage'].text())
        widget.cancel.click()
        self.assertEqual([True], cancelled)
