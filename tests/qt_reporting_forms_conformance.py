import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton

from application.desktop.contract import QuickReportScreen
from qt_ui.bootstrap import create_qt_application
from qt_ui.reporting_forms import QtExportForm, QtQuickReport
from tests.parity.reporting_cases import export_form, quick_report_screen


class QtReportingFormsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-reporting-test"])

    def tearDown(self):
        for widget in self.application.topLevelWidgets():
            widget.close()
            widget.deleteLater()
        self.application.processEvents()

    def test_quick_report_renders_plain_text_and_copies_exact_payload(self):
        copied: list[str] = []
        report = QtQuickReport(quick_report_screen(), lambda text: not copied.append(text))
        report.show()
        self.application.processEvents()
        labels = {label.text() for label in report.findChildren(QLabel)}
        self.assertTrue({
            "Показники за Червень 2026",
            "Електрика",
            "Газ & вода <без markup>",
            "Реквізити + показники:",
            "10000000000001 4210 10450",
            "Особовий рахунок:",
            "1000000002",
            "1836",
        }.issubset(labels))
        copies = [
            button for button in report.findChildren(QPushButton)
            if button.property("copyPayload") is not None
        ]
        self.assertEqual(3, len(copies))
        self.assertIs(copies[0], report.focusWidget())
        copies[1].click()
        self.assertEqual(["1000000002"], copied)
        self.assertEqual("Скопійовано", copies[1].text())
        # A value can be selected without a mouse: Tab stops at it before its copy command.
        copies[1].setFocus()
        QTest.keyClick(copies[1], Qt.Key.Key_Tab)
        value = report.focusWidget()
        assert isinstance(value, QLabel), value
        self.assertEqual("1836", value.text())

    def test_empty_quick_report_is_renderable(self):
        screen = quick_report_screen()
        empty = QuickReportScreen(
            screen.period,
            screen.window_title,
            screen.title,
            (),
            screen.copy_label,
            screen.copied_label,
        )
        report = QtQuickReport(empty, lambda _text: True)
        self.assertEqual([], [
            button for button in report.findChildren(QPushButton)
            if button.property("copyPayload") is not None
        ])

    def test_export_defaults_submission_and_cancel(self):
        submissions = []
        cancelled = []
        form = QtExportForm(export_form(), submissions.append, lambda: cancelled.append(True))
        form.show()
        self.application.processEvents()
        start = form.findChild(QComboBox, "export-start")
        end = form.findChild(QComboBox, "export-end")
        assert start is not None and end is not None
        self.assertEqual("2026-04", start.currentText())
        self.assertEqual("2026-06", end.currentText())
        start.setCurrentText("2026-05")
        end.setCurrentText("2026-05")
        submit = form.findChild(QPushButton, "export-submit")
        assert submit is not None
        submit.click()
        self.assertEqual(("2026-05", "2026-05"), (
            submissions[0].start_period,
            submissions[0].end_period,
        ))
        next(button for button in form.findChildren(QPushButton) if button.text() == "Скасувати").click()
        self.assertEqual([True], cancelled)

    def test_invalid_export_invariants_fail_before_render(self):
        invalid_forms = (
            (export_form(periods=()), "no periods"),
            (
                export_form(periods=("2026-06", "2026-06")),
                "duplicate periods",
            ),
            (
                export_form(default_start="2025-01"),
                "defaults are not available",
            ),
            (
                export_form(
                    default_start="2026-06",
                    default_end="2026-04",
                ),
                "default range is reversed",
            ),
        )
        for model, message in invalid_forms:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    QtExportForm(model, lambda _command: None, lambda: None)


if __name__ == "__main__":
    unittest.main()
