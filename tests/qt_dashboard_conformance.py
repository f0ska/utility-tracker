import os
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QLabel,
    QPushButton,
    QWidget,
)

from application.desktop.contract import ActionKey
from qt_ui.bootstrap import create_qt_application
from qt_ui.controls import CopyAmountButton, OverflowMenu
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
        self.assertTrue({"warning", "info", "unpaid"}.issubset(tones))

        self._button("Швидкий звіт").click()
        self._button("Детально").click()
        for key in (
            ActionKey.BILLED,
            ActionKey.PAY,
            ActionKey.SKIP,
            ActionKey.CANCEL_SKIP,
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
        copies = self.dashboard.widget.findChildren(CopyAmountButton)
        self.assertEqual([True, False, True, True], [check.isEnabled() for check in checks])
        self.assertEqual(["12.50 грн", "5.00 грн", "7.25 грн"], [button.text() for button in copies])

        copies[0].click()
        self.assertEqual(
            [("copy", Decimal("12.50"))],
            self.callbacks.calls,
        )

    def test_copy_feedback_is_shown_only_for_a_copied_amount(self):
        copy = self.dashboard.widget.findChildren(CopyAmountButton)[0]
        self.assertEqual("Копіювати суму: 12.50 грн", copy.accessibleName())
        copy.click()
        self.assertEqual("Скопійовано", copy.toolTip())
        self.assertEqual("Скопійовано: 12.50 грн. Копіювати знову", copy.accessibleName())
        self.assertEqual(1500, copy._feedback.interval())
        copy._feedback.timeout.emit()
        self.assertEqual("Копіювати суму", copy.toolTip())

        copy.click()
        with patch.object(self.callbacks, "copy_retained_amount", return_value=False):
            copy.click()
        self.assertEqual("Копіювати суму", copy.toolTip())
        copy.click()
        self.dashboard.widget.hide()
        self.assertEqual("Копіювати суму", copy.toolTip())
        self.assertFalse(copy._feedback.isActive())

    def test_card_menu_holds_skip_commands_and_works_from_the_keyboard(self):
        menu = self.dashboard.widget.findChild(OverflowMenu)
        assert menu is not None
        self.assertEqual("Дії картки", menu.accessibleName())
        items = menu.popup.findChildren(QPushButton)
        self.assertEqual([ActionKey.SKIP.value, ActionKey.CANCEL_SKIP.value], [item.text() for item in items])
        menu.click()
        self.assertTrue(menu.popup.isVisible())
        items[0].setFocus()
        QTest.keyClick(items[0], Qt.Key.Key_Down)
        self.assertTrue(items[1].hasFocus())
        QTest.keyClick(items[1], Qt.Key.Key_Return)
        self.assertFalse(menu.popup.isVisible())
        self.assertEqual([EXPECTED_DASHBOARD_ACTION_CALLS[-1]], self.callbacks.calls)
        menu.click()
        QTest.keyClick(menu.popup, Qt.Key.Key_Escape)
        self.assertFalse(menu.popup.isVisible())

    def test_page_fits_the_smallest_window_without_horizontal_scrolling(self):
        base = maximal_dashboard_screen()
        self.workflow.screen = replace(base, cards=tuple(
            replace(base.cards[0], service_key=str(index), title="Довга назва послуги постачальника")
            for index in range(3)
        ))
        self.dashboard.refresh()
        self.dashboard.widget.resize(800, 700)
        self.application.processEvents()
        content = self.dashboard.widget.widget()
        assert content is not None
        self.assertLessEqual(content.width(), self.dashboard.widget.viewport().width())
        cards = [frame for frame in content.findChildren(QFrame) if frame.property("role") == "card"]
        self.assertEqual(3, len(cards))
        self.assertEqual(cards[0].y(), cards[1].y())
        self.assertGreater(cards[2].y(), cards[0].y())
        for card in cards:
            self.assertGreaterEqual(card.width(), card.minimumSizeHint().width())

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
        def shown_total():
            return "".join(
                label.text() for frame in self.dashboard.widget.findChildren(QFrame)
                if frame.property("role") == "selection-total" for label in frame.findChildren(QLabel)
            )

        self.assertEqual("Разом: 7.25 грн  (1)", shown_total())
        checks[2].setChecked(True)
        self.assertEqual("Разом: 12.25 грн  (2)", shown_total())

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
