"""Application windows shown by the Qt shell."""
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QKeyEvent, QShowEvent
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from qt_ui.controls import TextLabel
from qt_ui.form_style import MODAL_MARGIN, FormPage, action_area, action_button
from qt_ui.scrolling import ScrollArea

_OUTER_MARGIN = 48
_FORM_WIDTH = 360


def _outermost(widget: QWidget) -> QWidget:
    window = widget.window()
    while (owner := window.parentWidget()) is not None:
        window = owner.window()
    return window


class ModalWindow(QDialog):
    """A modal window that opens as large as its content and stays inside the main window.

    A given size replaces both rules.
    """

    def __init__(self, title: str, parent: QWidget, *, size: QSize | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._views: list[QWidget] = []
        self._minimum_width = 1
        self._size = size

    @property
    def current_view(self) -> QWidget:
        return next(view for view in self._views if not view.isHidden())

    def add_view(self, view: Any, *, visible: bool = True) -> None:
        self._views.append(view)
        self._layout.addWidget(view)
        view.setVisible(visible)
        if isinstance(view, ScrollArea):
            self._minimum_width = _FORM_WIDTH
            content = view.widget()
            assert content is not None
            content.installEventFilter(self)

    def show_view(self, view: Any) -> None:
        for other in self._views:
            other.setVisible(other is view)

    def present(self) -> None:
        self.show()
        if self.focusWidget() is None:
            self.focusNextChild()
        focused = self.focusWidget()
        if isinstance(focused, QLineEdit):
            focused.selectAll()

    def close_form(self) -> None:
        self.accept()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Changed fields can need more width than the window opened with; a form never scrolls sideways.
        if event.type() == QEvent.Type.LayoutRequest and isinstance(watched, QWidget) and self.isVisible():
            needed = watched.minimumSizeHint().width()
            if needed > self.width():
                self.resize(needed, self.height())
        return super().eventFilter(watched, event)

    def showEvent(self, event: QShowEvent) -> None:
        if not event.spontaneous():
            if self._size is None:
                self._fit()
            else:
                self.resize(self._size)
        super().showEvent(event)

    def _fit(self) -> None:
        limit = _outermost(self).size() - QSize(_OUTER_MARGIN, _OUTER_MARGIN)
        view = self.current_view
        areas = [view] if isinstance(view, ScrollArea) else view.findChildren(ScrollArea)
        for area in areas:
            area.request_content_size(True)
        # Layouts keep sizes they measured before the stylesheet applied to their controls.
        for child in reversed(view.findChildren(QWidget)):
            child.ensurePolished()
            child.updateGeometry()
        natural = view.sizeHint().width()
        width = min(limit.width(), max(self._minimum_width, natural))
        height = view.heightForWidth(width) if view.hasHeightForWidth() else view.sizeHint().height()
        for area in areas:
            area.request_content_size(False)
        self.resize(width, min(limit.height(), height))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Only the focused command reacts to Enter; a field does not submit its form.
            event.ignore()
            return
        super().keyPressEvent(event)


def show_acknowledgement(title: str, message: str, role: str, parent: QWidget) -> QDialog:
    """Report an outcome in a modal window with one dismissal command."""
    dialog = ModalWindow(title, parent)
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setContentsMargins(MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN)
    layout.setSpacing(16)
    row = QHBoxLayout()
    # The message keeps its own width when the window is wider.
    row.addWidget(TextLabel(message, role="alert", tone=role))
    row.addStretch(1)
    layout.addLayout(row)
    dismiss = action_button("OK", dialog.accept)
    dismiss.setObjectName("acknowledge")
    layout.addWidget(action_area([dismiss]))
    dialog.add_view(body)
    dialog.present()
    return dialog


def confirm_action(
    parent: QWidget, title: str, details: Sequence[str], caption: str, run: Callable[[], None], *,
    destructive: bool = False,
) -> QDialog:
    """Ask before running; the safe answer has the initial focus."""
    dialog = ModalWindow(title, parent, size=QSize(560, 280))
    dialog.setProperty("role", "confirmation")
    page = FormPage(title)
    for text in details:
        page.add_widget(TextLabel(text), 16)
    cancel = action_button("Скасувати", dialog.close_form)

    def confirm() -> None:
        dialog.close_form()
        run()

    page.add_actions((cancel, action_button(caption, confirm, "danger" if destructive else "primary")))
    dialog.add_view(page)
    cancel.setFocus()
    dialog.present()
    return dialog


def choose_file(parent: QWidget, title: str, *, save_as: str | None = None) -> Path | None:
    """Ask for an existing file, or for the place of a new one. The system dialog offers only local files."""
    if save_as is None:
        name, _filter = QFileDialog.getOpenFileName(parent, title)
    else:
        name, _filter = QFileDialog.getSaveFileName(parent, title, save_as)
    return Path(name) if name else None
