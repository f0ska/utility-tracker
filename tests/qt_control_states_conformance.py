"""States of Qt controls that an untouched window does not show: keyboard focus and open lists."""
import os
import unittest
from collections.abc import Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QFocusFrame,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QWidget,
)

from presentation.appearance import ThemeMode
from presentation.palette import LIGHT
from qt_ui.appearance import apply_theme
from qt_ui.bootstrap import create_qt_application
from qt_ui.controls import (
    CheckBox,
    DisclosureButton,
    FoldButton,
    KeyDropDown,
    OverflowMenu,
    PageTabWidget,
)
from qt_ui.dialogs import ModalWindow


class QtControlStatesTests(unittest.TestCase):
    def setUp(self):
        self.app = create_qt_application(["qt-control-states"])
        apply_theme(ThemeMode.LIGHT)
        self.addCleanup(apply_theme, ThemeMode.AUTO)
        self.window = self.open_window()

    def open_window(self) -> QMainWindow:
        window = QMainWindow()
        window.resize(1000, 600)
        window.setCentralWidget(QWidget())
        window.show()
        window.activateWindow()
        self.app.processEvents()
        self.addCleanup(window.close)
        return window

    def place(self, *controls: QWidget) -> None:
        focused = self.window.focusWidget()
        if focused is not None:
            focused.clearFocus()
        content = QWidget()
        layout = QHBoxLayout(content)
        for control in controls:
            layout.addWidget(control)
        self.window.setCentralWidget(content)
        self.app.processEvents()

    def color(self, control: QWidget, x: int, y: int) -> str:
        """Colour of the window at a point of the control; negative ones count from its far edge."""
        at = control.mapTo(self.window, QPoint(x % control.width(), y % control.height()))
        return self.window.grab().toImage().pixelColor(at).name().upper()

    def ringed(self, control: QWidget, *, inset: int = 1, color: str = LIGHT["accent"]) -> bool:
        """Whether a ring runs along all four edges of the control."""
        middle_x, middle_y = control.width() // 2, control.height() // 2
        edges = {
            self.color(control, x, y) == color
            for x, y in ((middle_x, inset), (middle_x, -1 - inset), (inset, middle_y), (-1 - inset, middle_y))
        }
        self.assertEqual(1, len(edges), "Only a part of the ring is drawn")
        return edges.pop()

    def click(self, control: QWidget) -> None:
        window = control.window()
        QTest.mouseClick(
            window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
            control.mapTo(window, control.rect().center()),
        )
        self.app.processEvents()

    def key(self, key: Qt.Key, modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> None:
        window = self.app.focusWindow()
        assert window is not None
        QTest.keyClick(window, key, modifier)
        self.app.processEvents()

    def tab_to(self, control: QWidget) -> None:
        """Move the focus with the keyboard; it leaves the control first when it is already there."""
        for _step in range(10):
            self.key(Qt.Key.Key_Tab)
            if control.hasFocus():
                return
        self.fail("Tab does not reach the control")

    def test_button_shows_a_ring_along_its_edge_only_for_the_keyboard(self):
        plain, primary, sidebar = QPushButton("Детально"), QPushButton("Сплатити"), QPushButton("Панель")
        primary.setProperty("role", "primary")
        sidebar.setProperty("role", "sidebar")
        self.place(plain, primary, sidebar)
        # Colour and place of the ring; that of a filled button leaves a line of its fill outside.
        rings = {plain: (LIGHT["accent"], 1), primary: ("#FFFFFF", 1), sidebar: (LIGHT["accent"], 0)}
        for button, (color, inset) in rings.items():
            with self.subTest(button=button.text()):
                self.click(button)
                self.assertTrue(button.hasFocus())
                self.assertFalse(self.ringed(button, inset=inset, color=color))
                self.assertNotEqual(color, self.color(button, 14, button.height() // 2))
        self.tab_to(plain)
        for button, (color, inset) in rings.items():
            with self.subTest(button=button.text()):
                self.assertTrue(button.hasFocus())
                self.assertTrue(self.ringed(button, inset=inset, color=color))
            self.key(Qt.Key.Key_Tab)
        self.assertFalse(self.ringed(sidebar, inset=0))

    def test_ring_follows_a_button_that_changes_its_size(self):
        toggle = DisclosureButton("Розгорнути", "Згорнути всі фільтри")
        content = QWidget()
        toggle.setParent(content)
        self.window.setCentralWidget(content)
        toggle.adjustSize()
        self.app.processEvents()
        self.tab_to(toggle)
        self.assertTrue(self.ringed(toggle))
        width = toggle.width()
        self.key(Qt.Key.Key_Space)
        toggle.adjustSize()
        self.app.processEvents()
        self.assertGreater(toggle.width(), width)
        self.assertTrue(self.ringed(toggle))

    def test_choices_tabs_and_fold_headings_show_the_ring_of_the_keyboard(self):
        check, fold = CheckBox("Розраховано програмою:"), FoldButton(expanded=False)
        check.setProperty("role", "amount")
        fold.setText("Фільтри")
        tabs = PageTabWidget()
        for caption in ("Послуги", "Тарифи"):
            tabs.addTab(QWidget(), caption)
        self.place(check, fold, tabs)
        self.click(check)
        self.assertFalse(self.ringed(check, inset=0))
        self.tab_to(fold)
        self.assertEqual(LIGHT["accent"], self.color(fold, 0, fold.height() // 2))
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Right)
        bar = tabs.tabBar()
        self.assertTrue(bar.hasFocus())
        for index, expected in ((0, False), (1, True)):
            tab = bar.tabRect(index)
            self.assertEqual(expected, self.color(bar, tab.x(), tab.center().y()) == LIGHT["accent"])
        self.tab_to(check)
        self.assertTrue(self.ringed(check, inset=0))

    def test_focus_that_returns_with_its_window_keeps_its_ring(self):
        first, second = QPushButton("Перша"), QPushButton("Друга")
        self.place(first, second)
        self.click(first)
        for button, expected in ((first, False), (second, True)):
            with self.subTest(button=button.text()):
                other = self.open_window()
                self.assertFalse(button.hasFocus())
                self.assertFalse(self.ringed(button))
                other.close()
                self.window.activateWindow()
                self.app.processEvents()
                self.assertTrue(button.hasFocus())
                self.assertEqual(expected, self.ringed(button))
            self.key(Qt.Key.Key_Tab)

    def test_window_shows_a_ring_on_its_first_control_only_when_a_key_opened_it(self):
        opener = QPushButton("Сплатити")
        self.place(opener)
        self.assertFalse(opener.hasFocus())
        opened: list[ModalWindow] = []

        def open_dialog() -> None:
            first, second = QPushButton("Скасувати"), QPushButton("Зберегти")
            content = QWidget()
            layout = QHBoxLayout(content)
            layout.addWidget(first)
            layout.addWidget(second)
            dialog = ModalWindow("Платіж", self.window)
            dialog.add_view(content)
            dialog.present()
            opened.append(dialog)

        opener.clicked.connect(open_dialog)
        # A key also counts on a clicked opener, and a click on one that has a ring.
        for name, act, expected in (
            ("click", lambda: self.click(opener), False),
            ("key", lambda: self.key(Qt.Key.Key_Space), True),
            ("click on a ring", lambda: (self.tab_to(opener), self.click(opener)), False),
        ):
            with self.subTest(opened_by=name):
                act()
                dialog = opened[-1]
                first, second = (button for button in dialog.findChildren(QPushButton) if button.text())
                self.assertTrue(first.hasFocus())
                self.assertEqual(expected, bool(dialog.findChildren(QFocusFrame)))
                self.key(Qt.Key.Key_Tab)
                self.assertTrue(second.hasFocus())
                self.assertTrue(second.findChildren(QFocusFrame))
                dialog.reject()
                self.app.processEvents()
                self.window.activateWindow()
                self.app.processEvents()

    def test_key_on_a_clicked_control_shows_a_ring_only_with_a_modifier(self):
        button, tabs = QPushButton("Детально"), PageTabWidget()
        for caption in ("Послуги", "Тарифи"):
            tabs.addTab(QWidget(), caption)
        self.place(button, tabs)
        bar = tabs.tabBar()
        for control, key in ((button, Qt.Key.Key_Space), (bar, Qt.Key.Key_Right)):
            with self.subTest(control=type(control).__name__):
                self.click(button)
                # A click selects a tab without giving the focus to the tabs.
                control.setFocus()
                self.key(key)
                self.assertTrue(control.hasFocus())
                self.assertFalse(control.findChildren(QFocusFrame))
                self.key(Qt.Key.Key_Shift, Qt.KeyboardModifier.ShiftModifier)
                self.assertFalse(control.findChildren(QFocusFrame))
                self.key(Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
                self.assertTrue(control.findChildren(QFocusFrame))
        self.assertEqual(1, bar.currentIndex())

    def popup_cases(self, control: QWidget) -> list[tuple[str, tuple[Callable[[], None], ...], bool]]:
        """Ways to open and close the popup of a control, and whether it then shows its focus."""
        def click() -> None:
            self.click(control)

        def outside() -> None:
            popup = self.app.activePopupWidget()
            assert popup is not None
            QTest.mousePress(
                popup.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(-40, -40),
            )
            QTest.mouseRelease(self.window.windowHandle(), Qt.MouseButton.LeftButton)
            # A platform without a window manager does not activate the window below the popup.
            self.window.activateWindow()
            self.app.processEvents()

        def key(value: Qt.Key) -> Callable[[], None]:
            return lambda: self.key(value)

        return [
            ("click, Escape", (click, key(Qt.Key.Key_Escape)), True),
            ("click, click outside", (click, outside), False),
            ("key, click outside", (lambda: self.tab_to(control), key(Qt.Key.Key_Space), outside), False),
            ("key, Escape", (lambda: self.tab_to(control), key(Qt.Key.Key_Space), key(Qt.Key.Key_Escape)), True),
        ]

    def test_focus_that_returns_from_a_menu_shows_a_ring_only_after_a_key(self):
        menu = OverflowMenu("⋮", "Дії")
        menu.add_action("Змінити", lambda: None)
        self.place(QPushButton("Детально"), menu)
        for name, steps, expected in self.popup_cases(menu):
            with self.subTest(name):
                for step in steps:
                    step()
                self.assertFalse(menu.popup.isVisible())
                self.assertTrue(menu.hasFocus())
                self.assertEqual(expected, bool(menu.findChildren(QFocusFrame)))

    def test_drop_down_shows_its_focus_border_only_for_the_keyboard(self):
        for role in (None, "compact-choice", "workspace-selector"):
            choice, field = KeyDropDown(), QLineEdit("текст")
            choice.setProperty("role", role)
            for index, caption in enumerate(("Оселя", "Дача")):
                choice.add_choice(index, caption)
            self.place(field, choice)
            for name, steps, expected in self.popup_cases(choice):
                with self.subTest(name, role=role):
                    for step in steps:
                        step()
                    self.assertFalse(choice.view().isVisible())
                    self.assertTrue(choice.hasFocus())
                    self.assertEqual(expected, self.ringed(choice))
            self.click(field)
            self.assertTrue(self.ringed(field))
            self.assertFalse(self.ringed(choice))

    def test_focus_moved_from_a_disabled_or_removed_button_keeps_its_ring(self):
        for leave in (lambda button: button.setEnabled(False), lambda button: button.hide()):
            for pressed in (True, False):
                with self.subTest(pressed=pressed):
                    first, second = QPushButton("Скинути"), QPushButton("Згорнути")
                    self.place(first, second)
                    if pressed:
                        self.click(first)
                    else:
                        self.tab_to(first)
                    leave(first)
                    self.app.processEvents()
                    self.assertTrue(second.hasFocus())
                    self.assertEqual(not pressed, self.ringed(second))

    def test_list_opens_below_its_field_with_whole_rows_and_captions(self):
        long = "Дуже довга назва постачальника комунальних послуг міста"
        for captions, shown in (
            (("Оселя", None, "Керування оселями"), 3), (("Коротко", long), 2),
            (tuple(f"{long} {index}" for index in range(30)), 10),
        ):
            with self.subTest(choices=len(captions)):
                choice = KeyDropDown()
                for index, caption in enumerate(captions):
                    if caption is None:
                        choice.add_separator()
                    else:
                        choice.add_choice(index, caption)
                choice.setParent(self.window.centralWidget())
                choice.setGeometry(10, 10, 160, 40)
                choice.show()
                choice.showPopup()
                self.app.processEvents()
                view = choice.view()
                below = view.mapToGlobal(QPoint(0, 0)).y() - choice.mapToGlobal(QPoint(0, choice.height())).y()
                self.assertLessEqual(abs(below), 2)
                rows = [view.visualRect(view.model().index(row, 0)) for row in range(shown)]
                for caption, row in zip(captions, rows, strict=False):
                    self.assertTrue(view.viewport().rect().contains(row), row)
                    if caption is not None:
                        self.assertGreaterEqual(row.height(), 32)
                        self.assertGreaterEqual(row.width(), view.fontMetrics().horizontalAdvance(caption) + 16)
                self.assertEqual(len(captions) > shown, view.verticalScrollBar().isVisible())
                choice.hidePopup()
                choice.hide()


if __name__ == "__main__":
    unittest.main()
