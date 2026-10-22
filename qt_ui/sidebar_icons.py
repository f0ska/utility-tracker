"""Palette-aware, high-DPI SVG navigation buttons."""
from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QPushButton

from presentation.sidebar_icons import SIDEBAR_ICON_SIZE, SIDEBAR_ICONS
from qt_packaging import resource_path


class SidebarButton(QPushButton):
    def __init__(self, route, text):
        super().__init__(text)
        self._svg = resource_path(SIDEBAR_ICONS[route]).read_bytes()
        self._route_selected = False
        self.setIconSize(QSize(SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE))
        self.refresh_icon()

    def set_route_selected(self, selected):
        self._route_selected = selected
        self.refresh_icon()

    def refresh_icon(self):
        self.ensurePolished()
        palette = self.palette()
        color = QColor("#3b82f6") if self._route_selected else palette.color(QPalette.ColorRole.ButtonText)
        disabled = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
        icon = QIcon()
        dpr = self.devicePixelRatioF()
        for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Active, color),
                           (QIcon.Mode.Selected, color), (QIcon.Mode.Disabled, disabled)):
            svg = self._svg.replace(b'stroke="currentColor"', ('stroke="'+tint.name()+'"').encode())
            renderer = QSvgRenderer(svg)
            if not renderer.isValid():
                raise ValueError("Invalid bundled sidebar SVG")
            pixmap = QPixmap(round(SIDEBAR_ICON_SIZE*dpr), round(SIDEBAR_ICON_SIZE*dpr))
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter, QRectF(0, 0, SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE))
            painter.end()
            icon.addPixmap(pixmap, mode)
        self.setIcon(icon)

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, "_svg") and event.type() in (
            QEvent.Type.PaletteChange, QEvent.Type.StyleChange,
            QEvent.Type.EnabledChange, QEvent.Type.DevicePixelRatioChange,
        ):
            self.refresh_icon()
