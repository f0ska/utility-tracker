# pyright: reportMissingImports=false
import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from application.onboarding import OnboardingError, OnboardingState  # noqa: E402
from core.service_presets import BUILT_IN_PRESETS  # noqa: E402
from ui.onboarding import GtkInitialConfiguration  # noqa: E402


class RecordingWorkflow:
    def __init__(self):
        self.commands = []

    def state(self):
        return OnboardingState(BUILT_IN_PRESETS.all())

    def complete(self, command):
        self.commands.append(command)
        if not command.selected_keys:
            raise OnboardingError("Оберіть хоча б одну послугу")


class GtkInitialConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def build(self):
        self.workflow = RecordingWorkflow()
        self.completed = 0
        self.cancelled = 0
        return GtkInitialConfiguration(
            self.workflow,
            lambda: setattr(self, "completed", self.completed + 1),
            lambda: setattr(self, "cancelled", self.cancelled + 1),
        )

    def test_render_order_dependency_and_explicit_uncheck(self):
        widget = self.build()
        self.assertEqual(
            [preset.title for preset in BUILT_IN_PRESETS.all()],
            [check.get_label() for check in widget._checks.values()],
        )
        widget._checks["gas"].set_active(True)
        self.assertTrue(widget._checks["gas_dist"].get_active())
        widget._checks["gas_dist"].set_active(False)
        widget._complete()
        self.assertEqual(("gas",), self.workflow.commands[-1].selected_keys)

    def test_account_zero_error_and_cancel(self):
        widget = self.build()
        widget._complete()
        self.assertEqual("Оберіть хоча б одну послугу", widget.error.get_text())
        self.assertEqual(0, self.completed)
        widget._checks["water"].set_active(True)
        widget._accounts["water"].set_text(" 42 ")
        widget._complete()
        self.assertEqual({"water": " 42 "}, self.workflow.commands[-1].accounts)
        self.assertEqual(1, self.completed)
        widget._on_cancel()
        self.assertEqual(1, self.cancelled)
