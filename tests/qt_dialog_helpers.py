"""Reach the modal windows of the Qt shell in tests."""
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from qt_ui.dialogs import ModalWindow


def open_windows() -> list[ModalWindow]:
    """Visible modal windows, the most recently opened last."""
    return [
        window for owner in QApplication.topLevelWidgets()
        for window in owner.children()
        if isinstance(window, ModalWindow) and window.isVisible()
    ]


def rendered_labels(widget: QWidget) -> set[str]:
    return {label.text() for label in widget.findChildren(QLabel)}
