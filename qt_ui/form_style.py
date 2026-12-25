"""Shared Qt page composition; callers retain commands and navigation."""
from collections.abc import Iterable
from html import escape

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from presentation.palette import palette_for
from qt_ui.appearance import is_dark
from qt_ui.styles import blend

PAGE_MARGIN = 24
SECTION_SPACING = 24


class PageTitle(QLabel):
    """A page heading with its optional muted parent."""

    def __init__(self, title: str, parent_title: str | None = None):
        super().__init__(title)
        self._title, self._parent_title = title, parent_title
        self.setProperty("role", "page-title")
        self.setWordWrap(True)
        if parent_title is not None:
            self.setTextFormat(Qt.TextFormat.RichText)
            self.setAccessibleName(f"{parent_title} > {title}")
            self._render()

    def _render(self) -> None:
        colors = palette_for(is_dark())
        muted = blend(colors["ink"], colors["canvas"], 0.65)
        self.setText(
            f'<span style="color:{muted}">{escape(self._parent_title or "")} &gt; </span>{escape(self._title)}'
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if getattr(self, "_parent_title", None) is not None and event.type() == QEvent.Type.PaletteChange:
            self._render()


def heading_row(title: QLabel, commands: Iterable[QPushButton] = ()) -> QHBoxLayout:
    """Title at the left and its commands at the right of one centred row."""
    row = QHBoxLayout()
    row.setSpacing(6)
    row.addWidget(title, 1, Qt.AlignmentFlag.AlignVCenter)
    for index, command in enumerate(commands):
        if index == 0:
            row.addSpacing(10)
        row.addWidget(command, 0, Qt.AlignmentFlag.AlignVCenter)
    return row


def page_layout(content: QWidget) -> QVBoxLayout:
    layout = QVBoxLayout(content)
    layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
    layout.setSpacing(SECTION_SPACING)
    return layout


def content_card(*, spacing: int = 16) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setProperty("role", "card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 20, 20, 20)
    layout.setSpacing(spacing)
    return card, layout


def card_header(title: str, badge: QLabel | None = None) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(16)
    heading = QLabel(title)
    heading.setProperty("role", "card-title")
    heading.setWordWrap(True)
    row.addWidget(heading, 1)
    if badge is not None:
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
    return row
