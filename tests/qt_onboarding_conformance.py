import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit

from adapters.onboarding_sqlite import OnboardingPersistenceError
from application.onboarding import OnboardingError, OnboardingState
from core.service_presets import BUILT_IN_PRESETS
from qt_ui.onboarding import QtInitialConfiguration


class RecordingWorkflow:
    def __init__(self):
        self.commands = []

    def state(self):
        return OnboardingState(BUILT_IN_PRESETS.all())

    def complete(self, command):
        self.commands.append(command)
        if not command.selected_keys:
            raise OnboardingError("Оберіть хоча б одну послугу")


class QtInitialConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication(["onboarding-test"])

    def build(self):
        self.workflow = RecordingWorkflow()
        self.completed = 0
        self.cancelled = 0
        return QtInitialConfiguration(
            self.workflow,
            lambda: setattr(self, "completed", self.completed + 1),
            lambda: setattr(self, "cancelled", self.cancelled + 1),
        )

    def test_render_order_selection_dependency_and_explicit_uncheck(self):
        widget = self.build()
        self.assertEqual(
            [preset.title for preset in BUILT_IN_PRESETS.all()],
            [check.text() for check in widget.findChildren(QCheckBox)],
        )
        checks = {check.text(): check for check in widget.findChildren(QCheckBox)}
        checks["Газ (Споживання)"].setChecked(True)
        self.assertTrue(checks["Газ (Розподіл)"].isChecked())
        checks["Газ (Розподіл)"].setChecked(False)
        widget._complete()
        self.assertEqual(("gas",), self.workflow.commands[-1].selected_keys)

    def test_account_dto_zero_selection_error_and_cancel(self):
        widget = self.build()
        widget._complete()
        self.assertEqual("Оберіть хоча б одну послугу", widget.error.text())
        self.assertEqual(0, self.completed)
        checks = widget.findChildren(QCheckBox)
        checks[3].setChecked(True)
        entries = widget.findChildren(QLineEdit)
        entries[3].setText("  42 ")
        widget._complete()
        self.assertEqual({"water": "  42 "}, self.workflow.commands[-1].accounts)
        self.assertEqual(1, self.completed)
        widget._on_cancel()
        self.assertEqual(1, self.cancelled)
        self.assertIn("Початкове налаштування", [label.text() for label in widget.findChildren(QLabel)])

    def test_typed_persistence_failure_stays_open_without_completion_callback(self):
        widget = self.build()
        self.workflow.complete = lambda command: (_ for _ in ()).throw(
            OnboardingPersistenceError("тимчасова помилка")
        )
        widget.findChildren(QCheckBox)[0].setChecked(True)
        widget._complete()
        self.assertEqual("тимчасова помилка", widget.error.text())
        self.assertEqual(0, self.completed)
