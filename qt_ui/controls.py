"""Reusable Qt controls with the look of the GTK ones."""
from collections.abc import Hashable, Iterable

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionButton,
)

from presentation.palette import palette_for
from presentation.sidebar_icons import ARROW_ICON, CHECK_ICON
from qt_ui.appearance import is_dark
from qt_ui.icons import logo_pixmap, tinted_pixmap
from qt_ui.sidebar_icons import REPAINT_EVENTS
from qt_ui.styles import DISABLED_BUTTON_OPACITY, DISABLED_OPACITY, blend


class DropDown(QComboBox):
    """A combo box with the arrow GTK draws."""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        colors = palette_for(is_dark())
        arrow = tinted_pixmap(
            ARROW_ICON, colors["ink"] if self.isEnabled() else blend(colors["ink"], colors["input"], DISABLED_OPACITY), 16, self.devicePixelRatioF(),
        )
        with QPainter(self) as painter:
            painter.drawPixmap(self.width() - 31, (self.height() - 16) // 2, arrow)


class KeyDropDown(DropDown):
    """Caption selection with stable, opaque application keys."""

    def replace_choices(self, items: Iterable[tuple[Hashable, str]], selected: Hashable = None) -> None:
        self.blockSignals(True)
        self.clear()
        for key, title in items:
            self.addItem(title, key)
        self.setCurrentIndex(max(0, self.findData(selected)))
        self.blockSignals(False)

    def get_selected_key(self):
        return self.currentData()


class CheckBox(QCheckBox):
    """A check box with the mark GTK draws."""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        box = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        mark = tinted_pixmap(CHECK_ICON, palette_for(is_dark())["canvas"], 14, self.devicePixelRatioF())
        with QPainter(self) as painter:
            painter.drawPixmap(box.x() + (box.width() - 14) // 2, box.y() + (box.height() - 14) // 2, mark)


class GlyphLabel(QLabel):
    """A bundled glyph in a named palette colour."""

    def __init__(self, glyph: str, color: str, size: int):
        super().__init__()
        self._glyph, self._color, self._size = glyph, color, size
        self.setFixedSize(size, size)
        self._refresh()

    def _refresh(self) -> None:
        color = palette_for(is_dark())[self._color]
        self.setPixmap(tinted_pixmap(self._glyph, color, self._size, self.devicePixelRatioF()))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_glyph") and event.type() in REPAINT_EVENTS:
            self._refresh()


class LogoLabel(QLabel):
    """The application wordmark of the current theme."""

    def __init__(self, width: int):
        super().__init__()
        self._width = width
        self.setAccessibleName("UtilityTracker")
        self._refresh()

    def _refresh(self) -> None:
        self.setPixmap(logo_pixmap(is_dark(), self._width, self.devicePixelRatioF()))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_width") and event.type() in REPAINT_EVENTS:
            self._refresh()


class ElidedLabel(QLabel):
    """One line that shortens at the end; the complete text stays available."""

    def __init__(self):
        super().__init__()
        self._message = ""

    def set_message(self, message: str) -> None:
        self._message = message
        self.setAccessibleName(message)
        self.setToolTip(message)
        self._elide()

    def message(self) -> str:
        return self._message

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._message, Qt.TextElideMode.ElideRight, self.contentsRect().width(),
        ))


class IconButton(QPushButton):
    """A filled sidebar command whose leading glyph takes its caption colour."""

    def __init__(self, glyph: str, caption: str, color: str, *, size: int = 16, gap: int = 8):
        super().__init__(caption)
        self._glyph, self._color, self._size, self._gap = glyph, color, size, gap - 4
        self.setIconSize(QSize(size + self._gap, size))
        self._refresh()

    def _refresh(self) -> None:
        pixmap = tinted_pixmap(
            self._glyph, self._color, self._size, self.devicePixelRatioF(), trailing=self._gap,
        )
        icon = QIcon(pixmap)
        icon.addPixmap(tinted_pixmap(
            self._glyph, blend(self._color, palette_for(is_dark())["sidebar"], DISABLED_BUTTON_OPACITY),
            self._size, self.devicePixelRatioF(), trailing=self._gap,
        ), QIcon.Mode.Disabled)
        self.setIcon(icon)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_glyph") and event.type() in REPAINT_EVENTS:
            self._refresh()
