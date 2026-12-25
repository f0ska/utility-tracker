"""Shared Qt page and form composition; callers retain commands and navigation."""
from collections.abc import Callable, Iterable
from html import escape

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from presentation.palette import palette_for
from qt_ui.appearance import is_dark
from qt_ui.controls import DropDown, TextLabel
from qt_ui.layouts import ActionLayout, CardHeaderLayout
from qt_ui.scrolling import ScrollArea
from qt_ui.styles import blend

PAGE_MARGIN = 24
SECTION_SPACING = 24
MODAL_MARGIN = 20
MODAL_CONTENT_WIDTH = 760


class PageTitle(TextLabel):
    """A page heading with its optional muted parent."""

    def __init__(self, title: str, parent_title: str | None = None):
        super().__init__(title, role="page-title")
        self._title, self._parent_title = title, parent_title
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


def card_header(title: str, badge: QLabel | None = None) -> QWidget:
    header = QWidget()
    layout = CardHeaderLayout(header)
    layout.addWidget(TextLabel(title, role="card-title"))
    if badge is not None:
        layout.addWidget(badge)
    return header


def action_button(caption: str, run: Callable[[], None], role: str | None = None) -> QPushButton:
    """A command that also reacts to Enter while it has the focus."""
    button = QPushButton(caption)
    if role is not None:
        button.setProperty("role", role)
    button.setAutoDefault(True)
    button.clicked.connect(lambda _checked=False: run())
    return button


def action_area(commands: Iterable[QWidget] = ()) -> QWidget:
    """Commands aligned to the end, stacked where their row does not fit."""
    area = QWidget()
    layout = ActionLayout(area)
    for command in commands:
        # Commands of one row share the height of the tallest.
        command.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        layout.addWidget(command)
    return area


def _section_description(text: str) -> QLabel:
    # Only rich text can have the wider line pitch of a GTK section description.
    label = TextLabel(f'<div style="line-height: 125%">{escape(text)}</div>', role="section-description")
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setAccessibleName(text)
    return label


class FormSection:
    """Fields under an optional heading and description, 16 px apart."""

    def __init__(self, title: str | None = None, description: str | None = None):
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(16)
        if title or description:
            header = QVBoxLayout()
            header.setSpacing(5)
            if description is None:
                header.setContentsMargins(0, 6, 0, 7)
            elif title:
                header.setContentsMargins(0, 6, 0, 0)
            else:
                header.setContentsMargins(0, 2, 0, 9)
            if title:
                header.addWidget(TextLabel(title, role="section-title"))
            if description:
                header.addWidget(_section_description(description))
            self._layout.addLayout(header)

    def add(self, child: QWidget) -> None:
        self._layout.addWidget(child)

    def set_visible(self, visible: bool) -> None:
        """Hide or show the section together with the space above it."""
        holder = self.widget.parentWidget()
        assert holder is not None
        holder.setVisible(visible)


def field_row(section: FormSection, caption: str, control: QWidget, *, hint: str | None = None) -> None:
    """One field owns its caption, control and hint."""
    row = QWidget()
    layout = QVBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    label = TextLabel(caption)
    label.setBuddy(control)
    control.setAccessibleName(caption)
    layout.addWidget(label)
    layout.addWidget(control)
    if hint:
        layout.addWidget(TextLabel(hint, role="value-label"))
    section.add(row)


def entry_row(
    section: FormSection, caption: str, initial: object = "", *, editable: bool = True,
    lock_reason: str | None = None, show_hint: bool = True,
) -> QLineEdit:
    entry = QLineEdit("" if initial is None else str(initial))
    entry.setEnabled(editable)
    entry.setToolTip(lock_reason or "")
    field_row(section, caption, entry, hint=lock_reason if show_hint else None)
    return entry


def focus_entry(entry: QLineEdit) -> bool:
    """Return the focus to an editable field with its value selected."""
    if not entry.isEnabled():
        return False
    entry.setFocus()
    entry.selectAll()
    return True


def choice_row(section: FormSection, caption: str, control: DropDown) -> DropDown:
    field_row(section, caption, control)
    return control


class _ModalContent(QWidget):
    """Form content centred at its largest readable width."""

    def __init__(self, body: QWidget):
        super().__init__()
        body.setMaximumWidth(MODAL_CONTENT_WIDTH)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(body)


class FormPage(ScrollArea):
    """The body of a modal form: heading, sections and footer commands in one scroll area."""

    def __init__(self, title: str, description: str | None = None):
        super().__init__()
        body = QWidget()
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN, MODAL_MARGIN)
        self._body.setSpacing(0)
        self._body.addWidget(PageTitle(title))
        if description:
            self._body.addSpacing(8)
            self._body.addWidget(TextLabel(description))
        self._body.addStretch(1)
        self.setWidget(_ModalContent(body))

    def add_section(self, title: str | None = None, description: str | None = None) -> FormSection:
        section = FormSection(title, description)
        self._add(section.widget, SECTION_SPACING)
        return section

    def add_widget(self, child: QWidget) -> None:
        self._add(child, 0)

    def add_actions(self, commands: Iterable[QWidget]) -> None:
        self._add(action_area(commands), 16)

    def _add(self, child: QWidget, spacing: int) -> None:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, spacing, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(child)
        self._body.insertWidget(self._body.count() - 1, holder)
