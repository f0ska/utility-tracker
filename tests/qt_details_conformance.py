import os
import unittest
from dataclasses import replace
from typing import Any, cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QTableWidget,
    QTabWidget,
)

from application.desktop_contract import RowRole
from qt_ui.bootstrap import create_qt_application
from qt_ui.details import QtDetails
from tests.parity.details_cases import (
    RecordingDetailsCallbacks,
    maximal_details_screen,
)


class QtDetailsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-details-test"])

    def setUp(self):
        self.callbacks = RecordingDetailsCallbacks()
        self.details = QtDetails(self.callbacks)
        self.details.show(maximal_details_screen())
        self.details.widget.show()
        self.application.processEvents()

    def tearDown(self):
        self.details.widget.close()
        self.details.widget.deleteLater()
        self.application.processEvents()

    def test_screen_renders_summary_settlements_and_utility_tabs(self):
        labels = {
            label.text()
            for label in self.details.widget.findChildren(QLabel)
        }
        table_text = {
            item.text()
            for table in self.details.widget.findChildren(QTableWidget)
            for row in range(table.rowCount())
            for column in range(table.columnCount())
            if (item := table.item(row, column)) is not None
        }
        self.assertTrue({
            "Деталі за Червень & <2026>",
            "Зведена таблиця рахунків",
            "Оплати та баланс",
            "Особовий рахунок: ELEC-1",
            "Нараховується компанією",
        }.issubset(labels))
        self.assertTrue({
            "День",
            "10450",
            "Енергія",
            "43.20 грн",
        }.issubset(table_text))

        tabs = self.details.widget.findChild(QTabWidget)
        assert tabs is not None
        self.assertEqual(3, tabs.count())
        self.assertEqual(
            ["Зведена", "Електрика", "Сміття"],
            [tabs.tabText(index) for index in range(tabs.count())],
        )

    def test_table_roles_and_back_callback_are_preserved(self):
        bold_total_text = {
            item.text()
            for table in self.details.widget.findChildren(QTableWidget)
            for row in range(table.rowCount())
            for column in range(table.columnCount())
            if (item := table.item(row, column)) is not None
            and item.data(Qt.ItemDataRole.UserRole) == RowRole.TOTAL.value
            and item.font().bold()
        }
        bold_labels = {
            label.text()
            for label in self.details.widget.findChildren(QLabel)
            if label.property("rowRole") == RowRole.TOTAL.value
            and label.font().bold()
        }
        self.assertTrue({"Разом", "100.00 грн"}.issubset(bold_total_text))
        self.assertTrue({
            "Розраховано",
            "Сплачено",
            "Нараховано",
        }.issubset(bold_labels))

        back = self.details.widget.findChild(
            QPushButton,
            "details-back",
        )
        assert back is not None
        back.click()
        self.assertEqual([("close",)], self.callbacks.calls)

    def test_show_replaces_stale_screen_without_duplicate_tabs(self):
        self.details.show(maximal_details_screen(title="Оновлені деталі"))
        labels = {
            label.text()
            for label in self.details.widget.findChildren(QLabel)
        }
        self.assertIn("Оновлені деталі", labels)
        self.assertNotIn("Деталі за Червень & <2026>", labels)
        self.assertEqual(
            1,
            len(self.details.widget.findChildren(QTabWidget)),
        )

    def test_failed_render_preserves_the_previous_screen(self):
        screen = maximal_details_screen(title="Некоректні деталі")
        malformed = replace(
            screen.utilities[0],
            totals=(cast(Any, ("broken",)),),
        )
        invalid_screen = replace(screen, utilities=(malformed,))

        with self.assertRaises(ValueError):
            self.details.show(invalid_screen)
        labels = {
            label.text()
            for label in self.details.widget.findChildren(QLabel)
        }
        self.assertIn("Деталі за Червень & <2026>", labels)
        self.assertNotIn("Некоректні деталі", labels)


if __name__ == "__main__":
    unittest.main()
