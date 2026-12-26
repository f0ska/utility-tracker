"""Qt behaviour of the view contract that its screens rely on."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from qt_ui.bootstrap import create_qt_application
from qt_ui.controls import NumberField
from qt_ui.views import QtEditor


class QtViewsConformanceTests(unittest.TestCase):
    def setUp(self):
        self.app = create_qt_application(["qt-views"])
        self.window = QMainWindow()
        self.window.resize(1024, 700)
        self.window.show()
        self.addCleanup(self.window.close)

    def editor(self) -> QtEditor:
        editor = QtEditor("Синтетична форма", lambda: None, self.window)
        self.addCleanup(editor.close)
        return editor

    def test_repeated_error_returns_to_the_top_and_takes_the_focus(self):
        editor = self.editor()
        for index in range(30):
            editor.entry(index, f"Поле {index}")

        def fail():
            raise ValueError("Повторна помилка")

        command = editor.action("Зберегти", fail)
        editor.present()
        self.app.processEvents()
        bar = editor.page.verticalScrollBar()
        for _ in range(2):
            editor.entries[29].setFocus()
            bar.setValue(bar.maximum())
            self.assertGreater(bar.value(), 0)
            command.button.click()
            QTest.qWait(20)
            self.assertIs(editor.error, editor.window.focusWidget())
            top = editor.error.mapTo(editor.page.viewport(), QPoint(0, 0)).y()
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(top + editor.error.height(), editor.page.viewport().height())
            self.assertEqual("Повторна помилка", editor.error.accessibleName())
        self.assertTrue(editor.is_open)

    def test_typed_number_stays_within_its_limits(self):
        editor = self.editor()
        editor.number("zones", "Кількість зон", lower=1, upper=5)
        editor.present()
        self.app.processEvents()
        field = editor.numbers["zones"]
        assert isinstance(field, NumberField)
        reported = []
        editor.watch("zones", lambda: reported.append(field.value()))
        for typed, expected in (("99", 5), ("0", 1), ("3", 3)):
            with self.subTest(typed=typed):
                field.selectAll()
                QTest.keyClicks(field, typed)
                self.assertEqual(expected, editor.value("zones"))
        self.assertEqual([5, 1, 3], reported)
        editor.raise_limit("zones", 2)
        self.assertEqual(5, field.maximum())
        QTest.keyClick(field, Qt.Key.Key_Up)
        self.assertEqual(4, editor.value("zones"))

    def test_tab_follows_the_reading_order_of_fields_added_later(self):
        editor = self.editor()
        editor.entry("name", "Назва")
        readings = editor.body.add_section()
        editor.entry("month", "Місяць")
        command = editor.action("Зберегти", lambda: None)
        editor.present()
        self.app.processEvents()
        editor.entry("reading", "Показник", area=readings)
        self.app.processEvents()
        visited = []
        for _ in range(4):
            visited.append(editor.window.focusWidget())
            QTest.keyClick(visited[-1], Qt.Key.Key_Tab)
        dismiss = visited[3]
        self.assertEqual([editor.entries[key] for key in ("name", "reading", "month")], visited[:3])
        self.assertEqual("Закрити", dismiss.text())
        self.assertIs(command.button, editor.window.focusWidget())


if __name__ == "__main__":
    unittest.main()
