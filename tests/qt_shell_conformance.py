import os
import unittest
from decimal import Decimal
from typing import cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from application.desktop_interfaces import DesktopReadWorkflows
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)
from tests.parity.details_cases import maximal_details_screen


class StubReadWorkflow(StubDashboardWorkflow):
    def __init__(self):
        super().__init__(maximal_dashboard_screen())
        self.details_periods: list[str] = []

    def details(self, period: str):
        self.details_periods.append(period)
        return maximal_details_screen()


class RecordingDialogs:
    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []

    def show_info(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        del parent
        self.calls.append(("info", title, message))

    def show_error(
        self,
        parent: QWidget,
        title: str,
        message: str,
    ) -> None:
        del parent
        self.calls.append(("error", title, message))


class QtShellConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-shell-test"])

    def setUp(self):
        self.workflow = StubReadWorkflow()
        self.dialogs = RecordingDialogs()
        self.shell = QtShell(
            cast(DesktopReadWorkflows, self.workflow),
            self.dialogs,
        )
        self.shell.show()
        self.application.processEvents()

    def tearDown(self):
        self.shell.close()
        self.shell.deleteLater()
        self.application.processEvents()

    def test_dashboard_details_and_back_navigation(self):
        details = self.shell.findChild(QPushButton, "details")
        assert details is not None
        details.click()
        self.application.processEvents()
        self.assertEqual(["2026-06"], self.workflow.details_periods)
        self.assertEqual("details", self.shell.current_route)

        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("dashboard", self.shell.current_route)

    def test_preview_callbacks_are_explicit_and_copy_is_real(self):
        report = self.shell.findChild(QPushButton, "quick-report")
        assert report is not None
        report.click()
        self.assertEqual("info", self.dialogs.calls[-1][0])
        self.assertIn("наступному Qt slice", self.dialogs.calls[-1][2])

        self.shell.copy_amount(Decimal("12.50"))
        self.assertEqual("12.50", QApplication.clipboard().text())


if __name__ == "__main__":
    unittest.main()
