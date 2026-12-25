import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QLabel, QPushButton

from application.desktop.contract import HistoryPeriod, HistoryScreen
from core.households import HouseholdContext
from presentation.palette import LIGHT
from qt_ui.bootstrap import create_qt_application
from qt_ui.history import QtHistory
from tests.parity.history_cases import (
    RecordingHistoryCallbacks,
    StubHistoryWorkflow,
    empty_history_screen,
    maximal_history_screen,
    misplaced_payment_action,
    paged_history_screen,
)


class QtHistoryConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-history-test"])

    def setUp(self):
        self.workflow = StubHistoryWorkflow(maximal_history_screen())
        self.callbacks = RecordingHistoryCallbacks()
        self.history = QtHistory(self.workflow, self.callbacks)
        self.history.refresh()
        self.history.widget.show()
        self.application.processEvents()

    def tearDown(self):
        self.history.widget.close()
        self.history.widget.deleteLater()
        self.application.processEvents()

    def test_maximal_screen_renders_periods_summaries_and_tones(self):
        labels = {
            label.text()
            for label in self.history.widget.findChildren(QLabel)
        }
        self.assertTrue({
            "Історія платежів",
            "Червень 2026",
            "Травень 2026",
            "Сплачено: <123.45> & грн",
            "Сплачено: 0.00 грн",
        }.issubset(labels))
        summaries = [
            label for label in self.history.widget.findChildren(QLabel)
            if label.property("role") == "history-summary"
        ]
        document = QTextDocument()
        for summary, label in zip(maximal_history_screen().periods[0].services, summaries, strict=True):
            document.setHtml(label.text())
            self.assertEqual(f"{summary.title}: {summary.status_text}", document.toPlainText())
        colors = [LIGHT[name].lower() for name in ("secondary_ink", "warning_ink", "danger_ink", "success_ink")]
        for color in colors:
            self.assertTrue(any(color in label.text().lower() for label in summaries), color)

    def test_export_details_and_payment_commands(self):
        self._button("Експорт").click()
        self._button("Детально").click()
        self._button("Сплатити · Газ").click()

        payment = maximal_history_screen().periods[1].payment_targets[0].command
        self.assertEqual(
            [("export",), ("details", "2026-06"), ("action", payment)],
            self.callbacks.calls,
        )

    def test_pages_keep_their_place_until_the_workspace_changes(self):
        context = HouseholdContext("household", "history", 3)
        self.workflow.context = context
        self.workflow.screen = paged_history_screen(25, context)
        self.history.refresh()
        self.assertEqual([f"Month {index:02}" for index in range(12)], self._visible_months())
        self.assertFalse(self._button("Попередня").isEnabled())
        self.assertIn("Сторінка 1 з 3", self._labels())

        self._button("Наступна").click()
        self.history.refresh()
        self.assertEqual("Month 12", self._visible_months()[0])
        self._button("Детально").click()
        self.assertEqual(("period-12", context), self.callbacks.retained)
        self._button("Наступна").click()
        self.assertEqual(["Month 24"], self._visible_months())
        self.assertFalse(self._button("Наступна").isEnabled())
        self._button("Попередня").click()
        self.assertEqual("Month 12", self._visible_months()[0])

        self.workflow.context = HouseholdContext("household", "history", 4)
        self.history.refresh()
        self.assertEqual("Month 00", self._visible_months()[0])
        self.workflow.screen = paged_history_screen(12, context)
        self.history.refresh()
        self.assertNotIn("Наступна", [button.text() for button in self.history.widget.findChildren(QPushButton)])

    def _labels(self) -> list[str]:
        return [label.text() for label in self.history.widget.findChildren(QLabel)]

    def _visible_months(self) -> list[str]:
        return [text for text in self._labels() if text.startswith("Month ")]

    def _button(self, text: str) -> QPushButton:
        return next(button for button in self.history.widget.findChildren(QPushButton) if button.text() == text)

    def test_refresh_replaces_stale_periods_with_empty_message(self):
        self.workflow.screen = empty_history_screen()
        self.history.refresh()
        labels = {
            label.text()
            for label in self.history.widget.findChildren(QLabel)
        }
        self.assertIn("Історія порожня", labels)
        self.assertNotIn("Червень 2026", labels)

    def test_action_owned_by_another_screen_fails_before_replacing_content(self):
        screen = maximal_history_screen()
        period = screen.periods[0]
        invalid = HistoryPeriod(
            period.period,
            period.title,
            period.paid_total_display,
            period.services,
            (misplaced_payment_action(),),
        )
        self.workflow.screen = HistoryScreen(
            screen.title,
            (invalid,),
            None,
            screen.export_label,
        )

        with self.assertRaisesRegex(ValueError, "Unsupported history action"):
            self.history.refresh()
        labels = {
            label.text()
            for label in self.history.widget.findChildren(QLabel)
        }
        self.assertIn("Червень 2026", labels)


if __name__ == "__main__":
    unittest.main()
