"""Reach and watch the windows of the Qt shell in tests."""
from unittest import TestCase

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMainWindow, QWidget

from qt_ui.dialogs import ModalWindow


class WindowWatch(QObject):
    """Fail a test in which a widget appears as a window of its own.

    Only main windows, dialogs, popups, tool tips and the views a test shows itself may do so.
    """

    def __init__(self, test: TestCase):
        super().__init__()
        self.expected: list[QWidget] = []
        self._strays: list[str] = []
        application = QApplication.instance()
        assert application is not None
        application.installEventFilter(self)
        test.addCleanup(self._finish, test)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show and isinstance(watched, QWidget) and watched.isWindow()
            and not isinstance(watched, (QMainWindow, QDialog)) and watched not in self.expected
            and watched.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
        ):
            self._strays.append(f"{type(watched).__name__} {watched.width()}x{watched.height()}")
        return False

    def _finish(self, test: TestCase) -> None:
        application = QApplication.instance()
        assert application is not None
        application.removeEventFilter(self)
        test.assertEqual([], self._strays)


def open_windows() -> list[ModalWindow]:
    """Visible modal windows, the most recently opened last."""
    return [
        window for owner in QApplication.topLevelWidgets()
        for window in owner.children()
        if isinstance(window, ModalWindow) and window.isVisible()
    ]


def rendered_labels(widget: QWidget) -> set[str]:
    return {label.text() for label in widget.findChildren(QLabel)}
