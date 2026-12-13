import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel, QPushButton

from application.desktop.contract import (
    ActionKey,
    ActionTone,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.history import QtHistory
from tests.parity.history_cases import (
    RecordingHistoryCallbacks,
    StubHistoryWorkflow,
    empty_history_screen,
    maximal_history_screen,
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
        for summary in maximal_history_screen().periods[0].services:
            self.assertIn(f"{summary.title}: {summary.status_text}", labels)
            matching = [
                label for label in self.history.widget.findChildren(QLabel)
                if label.text() == f"{summary.title}: {summary.status_text}"
            ]
            self.assertEqual(summary.tone.value, matching[0].property("tone"))

    def test_export_details_and_disabled_action_contract(self):
        buttons = self.history.widget.findChildren(QPushButton)
        by_text = {button.text(): button for button in buttons}
        by_text["Експорт"].click()
        by_text["Детально"].click()
        by_text["Недоступно"].click()

        self.assertFalse(by_text["Недоступно"].isEnabled())
        self.assertEqual("Немає деталей", by_text["Недоступно"].toolTip())
        self.assertEqual(
            [("export",), ("details", "2026-06")],
            self.callbacks.calls,
        )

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
            (HistoryAction(
                ActionKey.PAY,
                "Сплатити",
                ActionTone.SUCCESS,
            ),),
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
