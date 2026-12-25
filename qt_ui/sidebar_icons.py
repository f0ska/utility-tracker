"""Palette-aware, high-DPI navigation buttons."""
from PySide6.QtCore import QEvent, QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton

from presentation.palette import palette_for
from presentation.sidebar_icons import SIDEBAR_ICON_SIZE, SIDEBAR_ICONS
from qt_ui.appearance import is_dark
from qt_ui.icons import tinted_pixmap
from qt_ui.styles import DISABLED_SIDEBAR_OPACITY, blend

_CAPTION_GAP = 6  # Added to the 4 px that QPushButton leaves after its icon.
REPAINT_EVENTS = (
    QEvent.Type.PaletteChange, QEvent.Type.StyleChange, QEvent.Type.DevicePixelRatioChange,
)


class SidebarButton(QPushButton):
    def __init__(self, icon: str, text: str):
        super().__init__(text)
        self._glyph = SIDEBAR_ICONS[icon]
        self._active = False
        self.setProperty("role", "sidebar")
        self.setIconSize(QSize(SIDEBAR_ICON_SIZE + _CAPTION_GAP, SIDEBAR_ICON_SIZE))
        self.refresh_icon()

    def set_active(self, active: bool) -> None:
        if active == self._active:
            return
        self._active = active
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)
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
        if hasattr(self, "_active") and event.type() in REPAINT_EVENTS:
            self.refresh_icon()
