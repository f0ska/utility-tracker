import os
import unittest
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QVariantAnimation
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QPushButton,
)

from application.desktop.contract import (
    ActionKey,
    ConflictError,
    DesktopActionCommand,
    DesktopWorkflowError,
    FieldProblem,
    MutationResult,
    PeriodFormMode,
    RefreshTarget,
    ValidationError,
)
from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdContext
from core.metering_records import Household, HouseholdManagementRow
from presentation.appearance import ThemeMode
from presentation.palette import DARK, LIGHT
from qt_ui.appearance import QtAppearance
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell
from tests.parity.billing_form_cases import billed_form, payment_form
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)
from tests.parity.details_cases import maximal_details_screen
from tests.parity.history_cases import paged_history_screen
from tests.parity.period_form_cases import period_form
from tests.parity.reporting_cases import export_form, quick_report_screen
from tests.qt_dialog_helpers import WindowWatch, open_windows


class StubReadWorkflow(StubDashboardWorkflow):
    def validate_context(self, context):
        if context not in (None, self.context):
            raise ConflictError('Stale test context')

    def __init__(self):
        super().__init__(replace(maximal_dashboard_screen(), has_saved_charge=True))
        self.details_periods: list[str] = []
        self.period_form_periods: list[str | None] = []
        self.period_submissions = []
        self.dashboard_calls = 0
        self.period_error: ValidationError | None = None
        self.billing_calls = []
        self.context = HouseholdContext('household', 'fixture', 1)

    def list_households(self):
        return (Household('fixture', 'Synthetic household'),)

    def list_household_management(self):
        return (HouseholdManagementRow('fixture', 'Synthetic household'),)

    def meter_installations(self, context):
        return ()

    def list_accounts(self):
        return ()

    def dashboard(self):
        self.dashboard_calls += 1
        return super().dashboard()

    def details(self, period: str):
        self.details_periods.append(period)
        return maximal_details_screen()

    def history(self):
        return paged_history_screen(12, self.context)

    def quick_report(self, period: str):
        self.quick_report_period = period
        return quick_report_screen()

    def export_form(self):
        return export_form()

    def period_form(self, period: str | None = None, *, installation_labels=False, amend=False):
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

    def billed_form(self, period, service_key):
        self.billing_calls.append(("billed_form", period, service_key))
        return billed_form()

    def submit_billed(self, command):
        self.billing_calls.append(("submit_billed", command))
        return self._billing_result("Нарахування збережено")

    def payment_form(self, period, service_key):
        self.billing_calls.append(("payment_form", period, service_key))
        return payment_form()

    def submit_payment(self, command):
        self.billing_calls.append(("submit_payment", command))
        return self._billing_result("Оплату збережено")

    def execute_action(self, command):
        self.billing_calls.append((command.action.value, command.period, command.service_key))
        return self._billing_result("")

    @staticmethod
    def _billing_result(notice):
        return MutationResult(
            notice,
            frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )

def record_acknowledgements(shell):
    """Replace the shell's modal acknowledgements with a list of (kind, title, message)."""
    calls: list[tuple[str, str, str]] = []

    def show(title, message, role, parent=None):
        del parent
        calls.append((role, title, message.removeprefix("❌ ")))

    shell.show_acknowledgement = show
    return calls


class QtShellConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-shell-test"])

    def setUp(self):
        WindowWatch(self)
        self.workflow = StubReadWorkflow()
        self.shell = QtShell(cast(DesktopWorkflows, self.workflow))
        self.acknowledged = record_acknowledgements(self.shell)
        self.shell.show()
        self.application.processEvents()

    def visible_pages(self):
        return [
            route for route, page in self.shell._pages.items()
            if page.isVisibleTo(self.shell)
        ]

    def finish_page_change(self):
        """End the transition at once: its own clock also counts the time events take."""
        transition = self.shell._stack._transition
        self.assertIs(QVariantAnimation.State.Running, transition.state())
        transition.setCurrentTime(transition.duration())

    def test_window_opens_on_a_filled_dashboard(self):
        self.assertEqual("dashboard", self.shell.active_tab)
        self.assertEqual(["dashboard"], self.visible_pages())
        texts = {label.text() for label in self.shell.dashboard.widget.findChildren(QLabel)}
        self.assertIn("Поточний стан", texts)
        self.assertEqual(
            ["Панель", "Історія", "Лічильники", "Послуги оселі", "Послуги й тарифи", "Початок роботи"],
            [button.text() for button in self.shell.sidebar.values()],
        )

    def test_failed_page_keeps_route_highlight_and_page_together(self):
        failure = DesktopWorkflowError("fixture history failure")
        with patch.object(self.workflow, "history", side_effect=failure):
            self.shell.switch_tab("history")
        self.finish_page_change()
        self.assertEqual(("danger", "Помилка", "fixture history failure"), self.acknowledged[-1])
        self.assertEqual("history", self.shell.active_tab)
        self.assertEqual(["history"], self.visible_pages())
        self.assertTrue(self.shell.sidebar["history"].property("active"))
        self.assertFalse(self.shell.sidebar["dashboard"].property("active"))

    def test_sidebar_icons_and_window_follow_the_theme(self):
        def colors(button, mode=QIcon.Mode.Normal):
            image = button.icon().pixmap(button.iconSize(), mode).toImage()
            return {
                image.pixelColor(x, y).name().upper()
                for y in range(image.height()) for x in range(image.width())
                if image.pixelColor(x, y).alpha() == 255
            }

        appearance = self.application.findChild(QtAppearance)
        assert appearance is not None
        self.addCleanup(appearance.apply, ThemeMode.AUTO)
        for mode, palette in ((ThemeMode.DARK, DARK), (ThemeMode.LIGHT, LIGHT)):
            with self.subTest(theme=mode):
                appearance.apply(mode)
                self.application.processEvents()
                self.assertEqual({palette["primary_ink"]}, colors(self.shell.sidebar["dashboard"]))
                self.assertEqual({palette["muted"]}, colors(self.shell.sidebar["history"]))
                window = self.shell.grab().toImage()
                self.assertEqual(palette["sidebar"], window.pixelColor(3, 3).name().upper())
                self.assertEqual(palette["canvas"], window.pixelColor(230, 3).name().upper())

    def test_log_banner_reports_opens_and_hides_unseen_warnings(self):
        self.assertFalse(self.shell.log_banner.isVisible())
        seen = Mock()
        log = SimpleNamespace(
            get_log_status=lambda: {
                "unseen_count": 0 if seen.called else 2, "error_count": 0, "last_message": "запис",
            },
            get_log_path=lambda: "/synthetic/app.log", mark_logs_seen=seen,
        )
        with patch.object(QtShell, "application_log", log):
            self.shell.refresh_log_banner()
            self.assertTrue(self.shell.log_banner.isVisible())
            self.assertEqual(
                "Є нові попередження в журналі: 2. Останній запис: запис",
                self.shell.log_banner_label.message(),
            )
            for opened in (True, False):
                with patch("qt_ui.shell.QDesktopServices.openUrl", return_value=opened) as open_url:
                    button = self.shell.findChild(QPushButton, "open-log")
                    assert button is not None
                    button.click()
                self.assertEqual("/synthetic/app.log", open_url.call_args.args[0].toLocalFile())
            self.assertEqual(
                [("info", "Журнал", "Файл журналу:\n/synthetic/app.log")], self.acknowledged,
            )
            hide = self.shell.findChild(QPushButton, "hide-log-banner")
            assert hide is not None
            hide.click()
            self.assertFalse(self.shell.log_banner.isVisible())

    def test_acknowledgement_is_modal_and_does_not_block_the_event_loop(self):
        del self.shell.show_acknowledgement
        self.shell.show_error_dialog("Помилка", "Некоректні дані")
        dialog = next(
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        )
        self.assertTrue(dialog.isModal())
        self.assertEqual("Помилка", dialog.windowTitle())
        self.assertEqual(["❌ Некоректні дані"], [label.text() for label in dialog.findChildren(QLabel)])
        dismiss = dialog.findChild(QPushButton, "acknowledge")
        assert dismiss is not None
        dismiss.click()
        self.assertFalse(dialog.isVisible())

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
        self.assertEqual("details", self.shell.active_tab)

        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("dashboard", self.shell.active_tab)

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
        self.assertEqual("history", self.shell.active_tab)

        details = [
            button for button in self.shell.history.widget.findChildren(
                QPushButton
            )
            if button.text() == "Детально"
        ][0]
        details.click()
        self.application.processEvents()
        self.assertEqual("details", self.shell.active_tab)
        back = self.shell.findChild(QPushButton, "details-back")
        assert back is not None
        back.click()
        self.application.processEvents()
        self.assertEqual("history", self.shell.active_tab)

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
        self.assertEqual([], open_windows())

    def test_period_validation_keeps_dialog_open_and_focuses_field(self):
        self.workflow.period_error = ValidationError(
            "Некоректне значення",
            (FieldProblem(
                "gas_dist.quantity.distribution",
                "Обов’язкове поле",
            ),),
        )
        self.shell.show_readings_entry_dialog("2026-06")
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
            ("danger", "Помилка", "Некоректне значення"),
            self.acknowledged[-1],
        )
        self.assertEqual(
            "gas_dist.quantity.distribution",
            dialog.focusWidget().objectName(),
        )

    def test_billed_and_payment_dashboard_actions_open_real_forms(self):
        self.perform(ActionKey.BILLED)
        billed = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = billed.findChild(QPushButton, "billed-submit")
        assert submit is not None
        submit.click()

        self.perform(ActionKey.PAY)
        payment = [
            widget for widget in self.application.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible()
        ][0]
        submit = payment.findChild(QPushButton, "payment-submit")
        assert submit is not None
        submit.click()

        self.assertEqual(
            ["billed_form", "submit_billed", "payment_form", "submit_payment"],
            [call[0] for call in self.workflow.billing_calls],
        )

    def test_skip_commands_run_without_a_form(self):
        for key in (ActionKey.SKIP, ActionKey.CANCEL_SKIP):
            self.perform(key)
        self.assertEqual([], open_windows())
        self.assertEqual(["skip", "cancel_skip"], [call[0] for call in self.workflow.billing_calls])
        self.assertEqual([], self.acknowledged)
        self.assertEqual(3, self.workflow.dashboard_calls)

    def perform(self, key: ActionKey) -> None:
        self.shell.perform_retained_dashboard_action(
            DesktopActionCommand(self.workflow.context, key, "2026-06", "gas"),
        )
        self.application.processEvents()

    def test_entry_form_opens_inside_the_window_and_answers_to_the_keyboard(self):
        self.shell.resize(1024, 700)
        self.shell.show_readings_entry_dialog("2026-06")
        self.application.processEvents()
        window, = open_windows()
        self.assertTrue(window.isModal())
        self.assertLessEqual(window.height(), 700 - 48)
        self.assertEqual("electricity.reading.night", window.focusWidget().objectName())
        QTest.keyClick(window.focusWidget(), Qt.Key.Key_Return)
        self.assertEqual([], self.workflow.period_submissions)
        self.assertTrue(window.isVisible())
        QTest.keyClick(window.focusWidget(), Qt.Key.Key_Escape)
        self.assertEqual([], open_windows())

        self.shell.show_readings_entry_dialog("2026-06")
        self.application.processEvents()
        window, = open_windows()
        save = window.findChild(QPushButton, "period-submit")
        assert save is not None
        save.setFocus()
        QTest.keyClick(save, Qt.Key.Key_Return)
        self.assertEqual(1, len(self.workflow.period_submissions))
        self.assertEqual([], open_windows())

    def test_page_change_slides_and_ends_on_the_requested_page(self):
        self.shell.switch_tab("history")
        self.assertEqual(["dashboard", "history"], sorted(self.visible_pages()))
        stack = self.shell._stack
        self.assertEqual(250, stack._transition.duration())
        stack._transition.setCurrentTime(100)
        history, dashboard = self.shell._pages["history"], self.shell._pages["dashboard"]
        self.assertGreater(history.x(), 0)
        self.assertEqual(history.x() - stack.width(), dashboard.x())
        self.shell.switch_tab("dashboard")
        stack._transition.setCurrentTime(100)
        self.assertEqual(["dashboard", "history"], sorted(self.visible_pages()))
        self.assertLess(dashboard.x(), 0)
        self.assertEqual(dashboard.x() + stack.width(), history.x())
        self.finish_page_change()
        self.assertEqual(["dashboard"], self.visible_pages())
        self.assertEqual(0, dashboard.x())

    def test_refreshed_page_keeps_its_scroll_position(self):
        self.shell.resize(1024, 700)
        self.shell.switch_tab("history")
        self.finish_page_change()
        self.application.processEvents()
        bar = self.shell.history.widget.verticalScrollBar()
        bar.setValue(400)
        self.assertEqual(400, bar.value())
        self.shell.history.refresh()
        self.application.processEvents()
        self.assertEqual(400, bar.value())
        content = self.shell.history.widget.widget()
        assert content is not None
        self.assertLessEqual(
            content.width(), self.shell.history.widget.viewport().width(),
        )

if __name__ == "__main__":
    unittest.main()
