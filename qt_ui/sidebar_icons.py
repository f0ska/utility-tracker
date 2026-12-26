"""Palette-aware, high-DPI navigation buttons."""
from PySide6.QtCore import QEasingCurve, QEvent, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPaintEvent
from PySide6.QtWidgets import QPushButton

from presentation.palette import palette_for
from presentation.sidebar_icons import (
    GUIDE_ICON,
    SETTINGS_ICON,
    SIDEBAR_ICON_SIZE,
    SIDEBAR_ICONS,
)
from qt_ui.appearance import is_dark
from qt_ui.icons import tinted_pixmap
from qt_ui.styles import DISABLED_SIDEBAR_OPACITY, blend

HIGHLIGHT_FADE_MS = 200
# GTK takes the other entries' icons from its icon theme.
_ICONS = {**SIDEBAR_ICONS, "getting-started": GUIDE_ICON, "settings": SETTINGS_ICON}
_CAPTION_GAP = 6  # Added to the 4 px that QPushButton leaves after its icon.
REPAINT_EVENTS = (
    QEvent.Type.PaletteChange, QEvent.Type.StyleChange, QEvent.Type.DevicePixelRatioChange,
)


class SidebarButton(QPushButton):
    def __init__(self, icon: str, text: str):
        super().__init__(text)
        self._glyph = _ICONS[icon]
        self._active = False
        self.setProperty("role", "sidebar")
        self.setIconSize(QSize(SIDEBAR_ICON_SIZE + _CAPTION_GAP, SIDEBAR_ICON_SIZE))
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(HIGHLIGHT_FADE_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._fade.valueChanged.connect(lambda _color: self.update())
        self._highlight = self._highlight_color()
        self._fade.setEndValue(self._highlight)
        self.refresh_icon()

    def _highlight_color(self) -> QColor:
        colors = palette_for(is_dark())
        hovered = self.isEnabled() and self.underMouse()
        if self._active and self.isEnabled():
            return QColor(colors["primary_hover" if hovered else "primary_soft"])
        color = QColor(colors["primary_soft"])
        if not hovered:
            color.setAlpha(0)
        return color

    def _update_highlight(self, *, fade: bool) -> None:
        target = self._highlight_color()
        if target == self._fade.endValue():
            return
        shown = self._fade.currentValue() if self._fade.state() is QVariantAnimation.State.Running else self._highlight
        self._fade.stop()
        self._highlight = target
        self._fade.setStartValue(shown if fade and self.isVisible() else target)
        self._fade.setEndValue(target)
        if fade and self.isVisible():
            self._fade.start()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        running = self._fade.state() is QVariantAnimation.State.Running
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._fade.currentValue() if running else self._highlight)
            painter.drawRoundedRect(self.rect(), 8, 8)
        super().paintEvent(event)

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if hasattr(self, "_highlight") and event.type() in (
            QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange,
        ):
            self._update_highlight(fade=True)
        return handled

    def set_active(self, active: bool) -> None:
        if active == self._active:
            return
        self._active = active
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self._update_highlight(fade=True)
        self.refresh_icon()

    def refresh_icon(self) -> None:
        colors = palette_for(is_dark())
        color = colors["primary_ink"] if self._active else colors["muted"]
        icon = QIcon()
        for modes, tint in (
            ((QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Selected), color),
            ((QIcon.Mode.Disabled,), blend(colors["muted"], colors["sidebar"], DISABLED_SIDEBAR_OPACITY)),
        ):
            pixmap = tinted_pixmap(
                self._glyph, tint, SIDEBAR_ICON_SIZE, self.devicePixelRatioF(), trailing=_CAPTION_GAP,
            )
            for mode in modes:
                icon.addPixmap(pixmap, mode)
        self.setIcon(icon)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_highlight") and event.type() in REPAINT_EVENTS:
            self._update_highlight(fade=False)
            self.refresh_icon()
