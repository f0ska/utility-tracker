"""Shared Qt page and form composition; callers retain commands and navigation."""
from collections.abc import Callable, Iterable, Iterator, Sequence
from html import escape
from itertools import pairwise

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QAccessible, QAccessibleEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from presentation.palette import palette_for
from qt_ui.appearance import is_dark
from qt_ui.controls import DropDown, TextLabel
from qt_ui.layouts import ActionLayout, CardHeaderLayout, ClampLayout, TableLayout
from qt_ui.scrolling import ScrollArea
from qt_ui.styles import blend

PAGE_MARGIN = 24
SECTION_SPACING = 24
MODAL_MARGIN = 20
MODAL_CONTENT_WIDTH = 760
MODAL_TIGHTENING_WIDTH = 560


class PageTitle(TextLabel):
    """A page heading with its optional muted parent."""

    def __init__(self, title: str, parent_title: str | None = None):
        super().__init__(title, role="page-title")
        self._title, self._parent_title = title, parent_title
        if parent_title is not None:
            self.setAccessibleName(f"{parent_title} > {title}")
            self._render()

    def _render(self) -> None:
        colors = palette_for(is_dark())
        muted = blend(colors["ink"], colors["canvas"], 0.65)
        self.show_markup(
            f'<span style="color:{muted}">{escape(self._parent_title or "")} &gt; </span>{escape(self._title)}'
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if getattr(self, "_parent_title", None) is not None and event.type() == QEvent.Type.PaletteChange:
            self._render()


class HeadingRow(QHBoxLayout):
    """Title at the left and its commands at the right of one centred row."""

    def __init__(self, title: QLabel, commands: Iterable[QPushButton] = ()):
        super().__init__()
        self.setSpacing(16)
        self.addWidget(title, 1, Qt.AlignmentFlag.AlignVCenter)
        self._commands = QHBoxLayout()
        self._commands.setSpacing(6)
        for command in commands:
            self.add_command(command)

    def add_command(self, command: QPushButton) -> None:
        if self._commands.count() == 0:
            self.addLayout(self._commands)
            self.setAlignment(self._commands, Qt.AlignmentFlag.AlignVCenter)
        # Commands of one row share the height of the tallest.
        command.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._commands.addWidget(command)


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


def card_header(title: str, badge: QWidget | None = None) -> QWidget:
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
    ActionLayout(area)
    for command in commands:
        add_area_command(area, command)
    return area


def add_area_command(area: QWidget, command: QWidget) -> None:
    # Commands of one row share the height of the tallest.
    command.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
    layout = area.layout()
    assert layout is not None
    layout.addWidget(command)


def table_cell(text: str, *, header: bool = False, total: bool = False, numeric: bool = False) -> TextLabel:
    cell = TextLabel(text, role="table-header" if header else "table-cell")
    cell.setProperty("total", total)
    cell.setAlignment(
        (Qt.AlignmentFlag.AlignRight if numeric else Qt.AlignmentFlag.AlignLeft)
        | Qt.AlignmentFlag.AlignVCenter
    )
    return cell


def widget_cell(content: QWidget) -> QFrame:
    """A table cell with other content than text, centred in the height of its row."""
    cell = QFrame()
    cell.setProperty("role", "table-cell")
    layout = QVBoxLayout(cell)
    layout.setContentsMargins(10, 11, 10, 11)
    layout.addWidget(content, 0, Qt.AlignmentFlag.AlignVCenter)
    return cell


def table(columns: int, cells: Iterable[QWidget], *, expanding: Sequence[int] = ()) -> QWidget:
    """Rows of cells in reading order; the expanding columns share the spare width."""
    widget = QWidget()
    layout = TableLayout(columns, widget, expanding=expanding)
    for cell in cells:
        layout.addWidget(cell)
    return widget


def discard_widget(widget: QWidget) -> None:
    """Take a widget away; a command of its own may still be running."""
    widget.hide()
    widget.setParent(None)
    QTimer.singleShot(0, widget.deleteLater)


def clear_layout(layout: QLayout) -> None:
    while (item := layout.takeAt(0)) is not None:
        nested, widget = item.layout(), item.widget()
        if nested is not None:
            clear_layout(nested)
        elif widget is not None:
            discard_widget(widget)


def _section_description(text: str) -> QLabel:
    # Only rich text can have the wider line pitch of a GTK section description.
    label = TextLabel(role="section-description")
    label.show_markup(f'<div style="line-height: 125%">{escape(text)}</div>')
    label.setAccessibleName(text)
    return label


class Notice(TextLabel):
    """A highlighted message: focusable, but its text offers no selection or caret."""

    def __init__(self, role: str = "prompt") -> None:
        super().__init__(role=role)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def show_text(self, message: str) -> None:
        """Show the message, or take no space without one."""
        self.setText(message)
        self.setAccessibleName(message)
        self.setVisible(bool(message))
        if message:
            QAccessible.updateAccessibility(QAccessibleEvent(self, QAccessible.Event.Alert))


class FormFeedback(Notice):
    """The message of the last failure."""

    def __init__(self, inset: int = 11) -> None:
        super().__init__("form-error")
        self._inset = inset
        self._focus: QWidget = self
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.setInterval(0)
        self._reveal_timer.timeout.connect(self._reveal)

    def show_message(self, message: str, *, focus: QWidget | None = None) -> None:
        """Show the message and bring it into view, also when it repeats the previous one."""
        self.show_text(message)
        self._focus = focus or self
        # The position is known only after the layout made room for the message.
        self._reveal_timer.start()

    def clear_message(self) -> None:
        self._reveal_timer.stop()
        self.show_text("")

    def _reveal(self) -> None:
        if not (isinstance(self._focus, QLineEdit) and focus_entry(self._focus)):
            self._focus.setFocus()
        area = self.parentWidget()
        while area is not None and not isinstance(area, ScrollArea):
            area = area.parentWidget()
        if area is None:
            return
        content = area.widget()
        assert content is not None
        # The scroll range must already include every part shown together with the message.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        top = self.mapTo(content, QPoint(0, 0)).y()
        inset = min(self._inset, max(0, area.viewport().height() - self.height()))
        area.verticalScrollBar().setValue(top - inset)


def _tab_stops(layout: QLayout) -> Iterator[QWidget]:
    for index in range(layout.count()):
        item = layout.itemAt(index)
        assert item is not None
        widget = item.widget()
        inner = item.layout() if widget is None else widget.layout()
        if widget is not None and widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
            yield widget
        elif inner is not None:
            yield from _tab_stops(inner)


def order_tab_stops(content: QWidget) -> list[QWidget]:
    """Make Tab follow the reading order, whatever order the controls were created in."""
    layout = content.layout()
    assert layout is not None
    stops = list(_tab_stops(layout))
    for before, after in pairwise(stops):
        QWidget.setTabOrder(before, after)
    return stops


class FormSection:
    """Fields under an optional heading and description, 16 px apart unless spaced otherwise."""

    def __init__(self, title: str | None = None, description: str | None = None, *, spacing: int = 16):
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)
        if title or description:
            header = QVBoxLayout()
            header.setSpacing(6)
            if description is None:
                header.setContentsMargins(0, 6, 0, 7)
            elif not title:
                header.setContentsMargins(0, 2, 0, 9)
            if title:
                header.addWidget(TextLabel(title, role="section-title"))
            if description:
                header.addWidget(_section_description(description))
            self._layout.addLayout(header)

    def add(self, child: QWidget) -> None:
        self._layout.addWidget(child)

    def clear(self) -> None:
        clear_layout(self._layout)

    def set_visible(self, visible: bool) -> None:
        """Hide or show the section together with the space above it."""
        holder = self.widget.parentWidget()
        assert holder is not None
        holder.setVisible(visible)


def field_row(
    section: FormSection, caption: str, control: QWidget, *, hint: str | None = None, named: QWidget | None = None,
) -> None:
    """One field owns its caption, control and hint; the caption can name a part of the control."""
    row = QWidget()
    layout = QVBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    label = TextLabel(caption, natural_chars=30)
    label.setBuddy(named or control)
    (named or control).setAccessibleName(caption)
    layout.addWidget(label)
    layout.addWidget(control)
    if hint:
        layout.addWidget(TextLabel(hint, role="value-label"))
    section.add(row)


def entry_row(
    section: FormSection, caption: str, initial: object = "", *, editable: bool = True,
    lock_reason: str | None = None, show_hint: bool = True, hint: str | None = None,
) -> QLineEdit:
    entry = QLineEdit("" if initial is None else str(initial))
    entry.setEnabled(editable)
    entry.setToolTip(lock_reason or hint or "")
    field_row(section, caption, entry, hint=lock_reason if lock_reason and show_hint else hint)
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
    """Form content centred at its readable width."""

    def __init__(self, body: QWidget):
        super().__init__()
        ClampLayout(self, maximum=MODAL_CONTENT_WIDTH, threshold=MODAL_TIGHTENING_WIDTH).addWidget(body)


class _SpacedHolder(QWidget):
    """A part of a form with the space above it, which goes away together with the part."""

    def __init__(self, child: QWidget, spacing: int):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, spacing, 0, 0)
        layout.setSpacing(0)
        hidden = child.isHidden() and child.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
        layout.addWidget(child)
        child.installEventFilter(self)
        # Without a parent yet, a shown holder would be a window of its own.
        if hidden:
            self.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.setVisible(event.type() == QEvent.Type.ShowToParent)
        return super().eventFilter(watched, event)


class FormPage(ScrollArea):
    """Heading, sections and footer commands in one scroll area.

    The sections of a modal form are open; those of a page of the main window are cards.
    """

    def __init__(self, title: str | None = None, description: str | None = None, *, modal: bool = True):
        super().__init__()
        self._modal = modal
        body = QWidget()
        margin = MODAL_MARGIN if modal else PAGE_MARGIN
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(margin, margin, margin, margin)
        self._body.setSpacing(0)
        if title is not None:
            self._body.addWidget(PageTitle(title))
        if description:
            self._body.addSpacing(8)
            self._body.addWidget(TextLabel(description))
        self._body.addStretch(1)
        self.setWidget(_ModalContent(body) if modal else body)

    def add_section(
        self, title: str | None = None, description: str | None = None, *, before: QWidget | None = None,
    ) -> FormSection:
        """Add a section at the end, or before an area of commands."""
        section = FormSection(title, description)
        content: QWidget = section.widget
        if not self._modal:
            content, layout = content_card()
            layout.addWidget(section.widget)
        self._add(content, SECTION_SPACING, before)
        return section

    def add_widget(self, child: QWidget, spacing: int = 0, *, before: QWidget | None = None) -> None:
        self._add(child, spacing, before)

    def add_actions(self, commands: Iterable[QWidget]) -> QWidget:
        """Add footer commands and return their area for add_area_command."""
        area = action_area(commands)
        self._add(area, 16)
        return area

    def _add(self, child: QWidget, spacing: int, before: QWidget | None = None) -> None:
        holder = _SpacedHolder(child, spacing)
        following = before.parentWidget() if before is not None else None
        self._body.insertWidget(
            self._body.count() - 1 if following is None else self._body.indexOf(following), holder,
        )
