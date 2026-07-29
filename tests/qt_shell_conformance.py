import os
import unittest
from decimal import Decimal
from typing import cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QPushButton,
    QWidget,
)

from application.desktop_contract import (
    FieldProblem,
    MutationResult,
    PeriodFormMode,
    RefreshTarget,
    ValidationError,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell, ShellWorkflows
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)
from tests.parity.details_cases import maximal_details_screen
from tests.parity.history_cases import maximal_history_screen
from tests.parity.period_form_cases import period_form
from tests.parity.reporting_cases import export_form, quick_report_screen


class StubReadWorkflow(StubDashboardWorkflow):
    def __init__(self):
        super().__init__(maximal_dashboard_screen())
        self.details_periods: list[str] = []
        self.period_form_periods: list[str | None] = []
        self.period_submissions = []
        self.dashboard_calls = 0
        self.period_error: ValidationError | None = None

    def dashboard(self):
        self.dashboard_calls += 1
        return super().dashboard()

    def details(self, period: str):
        self.details_periods.append(period)
        return maximal_details_screen()

    def history(self):
        return maximal_history_screen()

    def quick_report(self, period: str):
        self.quick_report_period = period
        return quick_report_screen()

    def export_form(self):
        return export_form()

    def period_form(self, period: str | None = None):
        self.period_form_periods.append(period)
        return period_form(
            PeriodFormMode.AMEND if period else PeriodFormMode.CREATE,
            period or "2026-07",
        )

    def submit_period(self, command):
        if self.period_error is not None:
            raise self.period_error
        self.period_submissions.append(command)
        return MutationResult(
            "Показники збережено",
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )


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
            cast(ShellWorkflows, self.workflow),
            self.dialogs,
        )
        self.shell.show()
        self.application.processEvents()

    def tearDown(self):
        for widget in self.application.topLevelWidgets():
            if isinstance(widget, QDialog):
                widget.close()
                widget.deleteLater()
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

    def test_quick_report_is_real_and_copy_amount_is_exact(self):
        report = self.shell.findChild(QPushButton, "quick-report")
        assert report is not None
        report.click()
        self.application.processEvents()
        self.assertEqual("2026-06", self.workflow.quick_report_period)
        dialogs = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ]
        self.assertEqual(1, len(dialogs))

        self.shell.copy_amount(Decimal("12.50"))
        self.assertEqual("12.50", QApplication.clipboard().text())

    def test_history_details_back_navigation_and_export_form(self):
        history = self.shell.findChild(QPushButton, "route-history")
        assert history is not None
        history.click()
        self.application.processEvents()
        self.assertEqual("history", self.shell.current_route)

        details = [
            button for button in self.shell.history.widget.findChildren(
                QPushButton
            )
            if button.text() == "Детально"
        ][0]
        details.click()
        self.application.processEvents()
        self.assertEqual("details", self.shell.current_route)
        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("history", self.shell.current_route)

        export = self.shell.findChild(QPushButton, "history-export")
        assert export is not None
        export.click()
        self.application.processEvents()
        dialogs = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ]
        self.assertEqual(1, len(dialogs))

    def test_period_form_submits_and_applies_refreshes(self):
        readings = self.shell.findChild(QPushButton, "open-period-form")
        assert readings is not None
        readings.click()
        self.application.processEvents()
        self.assertEqual([None], self.workflow.period_form_periods)
        dialog = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = dialog.findChild(QPushButton, "period-submit")
        assert submit is not None
        submit.click()
        self.application.processEvents()

        self.assertEqual(1, len(self.workflow.period_submissions))
        self.assertEqual(2, self.workflow.dashboard_calls)
        self.assertFalse(dialog.isVisible())

    def test_period_validation_keeps_dialog_open_and_focuses_field(self):
        self.workflow.period_error = ValidationError(
            "Некоректне значення",
            (FieldProblem(
                "gas_dist.quantity.distribution",
                "Обов’язкове поле",
            ),),
        )
        self.shell.open_period_form("2026-06")
        self.application.processEvents()
        dialog = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = dialog.findChild(QPushButton, "period-submit")
        assert submit is not None
        submit.click()
        self.application.processEvents()

        self.assertTrue(dialog.isVisible())
        self.assertEqual(
            ("error", "Помилка", "Некоректне значення"),
            self.dialogs.calls[-1],
        )
        self.assertEqual(
            "gas_dist.quantity.distribution",
            dialog.focusWidget().objectName(),
        )


if __name__ == "__main__":
    unittest.main()
