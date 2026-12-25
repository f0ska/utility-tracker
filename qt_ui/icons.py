"""Bundled symbolic glyphs drawn in a palette colour at the device scale."""
import re
from functools import cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from qt_packaging import resource_path

LOGOS = {False: "assets/logo-light.svg", True: "assets/logo-dark.svg"}

_FILL = re.compile(rb'fill="#[0-9a-fA-F]{6}"')


@cache
def _glyph(name: str) -> bytes:
    return resource_path(name).read_bytes()


def tinted_pixmap(name: str, color: str, size: int, ratio: float, *, trailing: int = 0) -> QPixmap:
    """Draw a square glyph, optionally followed by blank space before a caption."""
    paint = color.encode()
    svg = _glyph(name).replace(b"currentColor", paint)
    svg = _FILL.sub(b'fill="' + paint + b'"', svg)
    renderer = QSvgRenderer(svg)
    if not renderer.isValid():
        raise ValueError(f"Invalid bundled icon: {name}")
    pixmap = QPixmap(round((size + trailing) * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def logo_pixmap(dark: bool, width: int, ratio: float) -> QPixmap:
    renderer = QSvgRenderer(_glyph(LOGOS[dark]))
    size = renderer.defaultSize()
    height = round(width * size.height() / size.width())
    pixmap = QPixmap(round(width * ratio), round(height * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    return pixmap
