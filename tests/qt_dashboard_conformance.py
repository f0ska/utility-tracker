import os
import unittest
from dataclasses import replace
from decimal import Decimal

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QPushButton,
    QToolButton,
    QWidget,
)

from application.desktop.contract import ActionKey
from qt_ui.bootstrap import create_qt_application
from qt_ui.dashboard import QtDashboard
from tests.parity.dashboard_cases import (
    EXPECTED_DASHBOARD_ACTION_CALLS,
    RecordingDashboardCallbacks,
    StubDashboardWorkflow,
    empty_dashboard_screen,
    maximal_dashboard_screen,
    status_tone_dashboard_screen,
)


class QtDashboardConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-dashboard-test"])

    def setUp(self):
        self.workflow = StubDashboardWorkflow(maximal_dashboard_screen())
        self.callbacks = RecordingDashboardCallbacks()
        self.dashboard = QtDashboard(self.workflow, self.callbacks)
        self.dashboard.refresh()
        self.dashboard.widget.show()
        self.application.processEvents()

    def tearDown(self):
        self.dashboard.widget.close()
        self.dashboard.widget.deleteLater()
        self.application.processEvents()

    def test_maximal_screen_renders_sections_tones_and_all_actions(self):
        labels = {
            label.text()
            for label in self.dashboard.widget.findChildren(QLabel)
        }
        self.assertTrue({
            "Увага",
            "Є борг",
            "Дані",
            "Все добре",
            "Поточний стан",
            "Газ",
            "Показник: 123",
            "Особовий рахунок: ABC",
            "Борг рахунку: 1.00 грн",
            "Не сплачено",
        }.issubset(labels))
        tones = {
            str(widget.property("tone"))
            for widget in self.dashboard.widget.findChildren(QWidget)
            if widget.property("tone") is not None
        }
        self.assertTrue({"warning", "info", "unpaid", "success"}.issubset(tones))

        self._button("Швидкий звіт").click()
        self._button("Детально").click()
        for key in (
            ActionKey.BILLED,
            ActionKey.PAY,
            ActionKey.SKIP,
            ActionKey.CANCEL_SKIP,
            ActionKey.CANCEL_PAYMENT,
        ):
            self._button(key.value).click()

        self.assertEqual(("report", "2026-06"), self.callbacks.calls[0])
        self.assertEqual(("details", "2026-06"), self.callbacks.calls[1])
        self.assertEqual(
            EXPECTED_DASHBOARD_ACTION_CALLS,
            self.callbacks.calls[2:],
        )

    def test_selectable_and_copyable_are_independent(self):
        checks = self.dashboard.widget.findChildren(QCheckBox)
        copies = [
            button
            for button in self.dashboard.widget.findChildren(QToolButton)
            if button.toolTip() == "Копіювати суму"
        ]
        self.assertTrue(checks[0].isEnabled())
        self.assertFalse(copies[0].isEnabled())
        self.assertFalse(checks[1].isEnabled())
        self.assertTrue(copies[1].isEnabled())

        copies[1].click()
        self.assertEqual(
            [("copy", Decimal("12.50"))],
            self.callbacks.calls,
        )

    def test_all_status_tones_are_preserved(self):
        self.workflow.screen = status_tone_dashboard_screen()
        self.dashboard.refresh()
        tones = {
            str(label.property("tone"))
            for label in self.dashboard.widget.findChildren(QLabel)
            if label.property("role") == "status-badge"
        }
        self.assertEqual(
            {"neutral", "paid", "prepaid", "unpaid", "warning"},
            tones,
        )

    def test_selection_uses_groups_and_refresh_clears_stale_state(self):
        checks = self.dashboard.widget.findChildren(QCheckBox)
        checks[0].setChecked(True)
        checks[3].setChecked(True)
        self.assertFalse(checks[0].isChecked())
        total = next(
            label
            for label in self.dashboard.widget.findChildren(QLabel)
            if "Разом:" in label.text()
        )
        self.assertIn("7.25 грн", total.text())
        self.assertIn("(1)", total.text())

        checks[2].setChecked(True)
        self.assertIn("12.25 грн", total.text())
        self.assertIn("(2)", total.text())

        self.workflow.screen = empty_dashboard_screen()
        self.dashboard.refresh()
        labels = {
            label.text()
            for label in self.dashboard.widget.findChildren(QLabel)
        }
        self.assertIn("Немає даних", labels)
        self.assertNotIn("Газ", labels)

    def test_unknown_selection_policy_fails_fast(self):
        self.workflow.screen = replace(
            maximal_dashboard_screen(),
            selection_policy="unknown",
        )
        with self.assertRaisesRegex(
            ValueError,
            "Unsupported dashboard selection policy",
        ):
            self.dashboard.refresh()

    def _button(self, text: str) -> QPushButton:
        return next(
            button
            for button in self.dashboard.widget.findChildren(QPushButton)
            if button.text() == text
        )

if __name__ == "__main__":
    unittest.main()
