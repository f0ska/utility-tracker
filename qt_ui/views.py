"""The view contract of shared screens built from Qt widgets."""
from collections.abc import Callable, Hashable, Iterable, Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QFrame, QLineEdit, QPushButton, QVBoxLayout, QWidget

from presentation.views import (
    CLOSE_CAPTION,
    CommandRole,
    Editor,
    FormArea,
    Page,
    SelectorItem,
    SelectorView,
)
from qt_ui.controls import KeyDropDown, NumberField, OverflowMenu, Tabs, TextLabel
from qt_ui.dialogs import ModalWindow
from qt_ui.form_style import (
    FormFeedback,
    FormPage,
    FormSection,
    PageTitle,
    action_area,
    action_button,
    add_area_command,
    add_heading_command,
    card_header,
    choice_row,
    clear_layout,
    content_card,
    entry_row,
    field_row,
    heading_row,
    order_tab_stops,
    page_layout,
    table,
    table_cell,
)
from qt_ui.scrolling import ScrollArea

_CARD_MENU = ("⋮", "Дії картки")


class QtCommand:
    def __init__(self, button: QPushButton):
        self.button = button

    def set_enabled(self, enabled: bool) -> None:
        self.button.setEnabled(enabled)

    def set_visible(self, visible: bool) -> None:
        self.button.setVisible(visible)

    def set_caption(self, caption: str) -> None:
        self.button.setText(caption)


def _command_button(caption: str, run: Callable[[], None], role: CommandRole) -> QPushButton:
    return action_button(caption, run, None if role == "secondary" else role)


class QtFormArea:
    """Form content inside a form section."""

    def __init__(self, section: FormSection):
        self.section = section

    def add_text(self, text: str) -> None:
        self.section.add(TextLabel(text))

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self.section.add(table(len(headers), [
            table_cell(value, header=index == 0, numeric=column in numeric_columns)
            for index, row in enumerate((headers, *rows)) for column, value in enumerate(row)
        ], expanding=expanding_columns))

    def add_section(self, title: str | None = None) -> "QtFormArea":
        nested = FormSection(title)
        self.section.add(nested.widget)
        return QtFormArea(nested)

    def clear(self) -> None:
        self.section.clear()


class QtEditor(Editor):
    def __init__(self, title: str, on_success: Callable[[], None], parent: QWidget, *, dismiss: str = CLOSE_CAPTION):
        super().__init__(on_success)
        self.window = ModalWindow(title, parent)
        self._open = False
        self.window.finished.connect(lambda _result: self._mark_closed())
        self.page = FormPage(title)
        self.error = FormFeedback()
        self.page.add_widget(self.error)
        self._body = QtFormArea(self.page.add_section())
        self.entries: dict[Hashable, QLineEdit] = {}
        self.choices: dict[Hashable, KeyDropDown] = {}
        self.numbers: dict[Hashable, NumberField] = {}
        self.actions = self.page.add_actions([action_button(dismiss, self.close)])
        self.window.add_view(self.page)

    @property
    def body(self) -> QtFormArea:
        return self._body

    def _section(self, area: FormArea | None) -> FormSection:
        if area is None:
            return self._body.section
        assert isinstance(area, QtFormArea)
        return area.section

    def entry(
        self, key: Hashable, caption: str, initial: object = "", *,
        area: FormArea | None = None, read_only: bool = False,
    ) -> QLineEdit:
        entry = entry_row(self._section(area), caption, initial)
        entry.setReadOnly(read_only)
        self.entries[key] = entry
        self._order_controls()
        return entry

    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None,
    ) -> KeyDropDown:
        control = KeyDropDown()
        control.replace_choices(items, selected)
        if control.count():
            choice_row(self._section(area), caption, control)
        else:
            unavailable = TextLabel(f"Немає доступних варіантів: {caption.lower()}", role="value-label")
            field_row(self._section(area), caption, unavailable)
        self.choices[key] = control
        self._order_controls()
        return control

    def number(self, key: Hashable, caption: str, *, lower: int, upper: int) -> None:
        control = NumberField(lower, upper)
        field_row(self._body.section, caption, control)
        self.numbers[key] = control
        self._order_controls()

    def raise_limit(self, key: Hashable, upper: int) -> None:
        control = self.numbers[key]
        control.set_upper(max(control.maximum(), upper))

    def text(self, key: Hashable) -> str:
        return self.entries[key].text()

    def key(self, key: Hashable) -> Any:
        value = self.choices[key].get_selected_key()
        if value is None:
            raise ValueError("Спочатку додайте необхідні дані для вибору")
        return value

    def value(self, key: Hashable) -> int:
        control = self.numbers[key]
        control.interpretText()
        return control.value()

    def take(self, key: Hashable) -> str:
        return self.entries.pop(key).text()

    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        if key in self.numbers:
            self.numbers[key].valueChanged.connect(lambda _value: callback())
        else:
            self.entries[key].textChanged.connect(lambda _text: callback())

    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> QtCommand:
        button = _command_button(caption, callback, role)
        add_area_command(self.actions, button)
        self._order_controls()
        return QtCommand(button)

    def show_error(self, message: str) -> None:
        self.error.show_message(message)

    def clear_error(self) -> None:
        self.error.clear_message()

    @property
    def is_open(self) -> bool:
        return self._open

    def _order_controls(self) -> list[QWidget]:
        content = self.page.widget()
        assert content is not None
        return order_tab_stops(content)

    def present(self) -> None:
        self._open = True
        next(stop for stop in self._order_controls() if stop.isVisibleTo(self.window) and stop.isEnabled()).setFocus()
        self.window.present()

    def close(self) -> None:
        self.window.close_form()

    def _mark_closed(self) -> None:
        self._open = False


class QtCard:
    """A record card that shows its menu and its commands once it has any."""

    def __init__(self, page: "QtPage", title: str):
        self._page = page
        self.widget, self._layout = content_card()
        self._header = card_header(title)
        self._layout.addWidget(self._header)
        self._space_header(6, 7)
        self._menu: OverflowMenu | None = None
        self._commands: QWidget | None = None

    def _space_header(self, above: int, below: int) -> None:
        """A title alone has the space of a section heading; a menu brings its own height."""
        self._header.setContentsMargins(0, above, 0, below)

    def add_text(self, text: str) -> None:
        self._layout.addWidget(TextLabel(text))

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        if self._commands is None:
            self._commands = action_area()
            self._layout.addWidget(self._commands)
        button = _command_button(caption, lambda: self._page.invoke(callback), role)
        add_area_command(self._commands, button)
        self._page.controls[key] = button

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
    ) -> None:
        if self._menu is None:
            self._menu = OverflowMenu(*_CARD_MENU)
            header = self._header.layout()
            assert header is not None
            header.addWidget(self._menu)
            self._space_header(0, 0)
        self._page.controls[key] = self._menu.add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive,
        )


class _TabPanel:
    def __init__(self, page: "QtPage"):
        self._page = page
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 24, 0, 0)
        self._layout.setSpacing(24)
        self._layout.addStretch(1)

    def _add(self, child: QWidget) -> None:
        self._layout.insertWidget(self._layout.count() - 1, child)

    def add_text(self, text: str) -> None:
        self._add(TextLabel(text))

    def add_card(self, title: str) -> QtCard:
        card = QtCard(self._page, title)
        self._add(card.widget)
        return card


class QtPage(Page):
    def __init__(self) -> None:
        content = QWidget()
        self._layout = page_layout(content)
        self.widget = ScrollArea(content)
        self.dialogs: list[QtEditor] = []
        self.controls: dict[Hashable, QPushButton] = {}
        self.tabs: Tabs | None = None

    def start(self, title: str) -> None:
        clear_layout(self._layout)
        self.controls = {}
        self.tabs = None
        self._heading = heading_row(PageTitle(title))
        self._layout.addLayout(self._heading)
        self.error = FormFeedback(inset=35)
        self._layout.addWidget(self.error)
        self._layout.addStretch(1)

    def _add(self, child: QWidget) -> None:
        self._layout.insertWidget(self._layout.count() - 1, child)

    def add_text(self, text: str) -> None:
        self._add(TextLabel(text))

    def add_card(self, title: str) -> QtCard:
        card = QtCard(self, title)
        self._add(card.widget)
        return card

    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[_TabPanel, ...]:
        tabs = self.tabs = Tabs()
        panels = tuple(_TabPanel(self) for _title in titles)
        for title, panel in zip(titles, panels):
            tabs.addTab(panel.widget, title)
        tabs.setCurrentIndex(selected)
        tabs.currentChanged.connect(on_select)
        self._add(tabs)
        return panels

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        button = _command_button(caption, lambda: self.invoke(callback), role)
        add_heading_command(self._heading, button)
        self.controls[key] = button

    def new_editor(self, title: str, on_success: Callable[[], None], *, dismiss: str = CLOSE_CAPTION) -> QtEditor:
        editor = QtEditor(title, on_success, self.widget.window(), dismiss=dismiss)
        self.dialogs.append(editor)
        return editor

    def show_error(self, message: str) -> None:
        self.error.show_message(message)

    def clear_error(self) -> None:
        self.error.clear_message()


class QtSelectorView(SelectorView):
    """The household selector as a drop-down whose unavailable rows cannot be chosen."""

    def __init__(self) -> None:
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 5, 0, 0)
        self._layout.setSpacing(0)
        self.selector: KeyDropDown | None = None
        self.command: QPushButton | None = None
        self._keys: list[Hashable] = []

    def _start(self) -> None:
        clear_layout(self._layout)
        self.selector = self.command = None
        separator = QFrame()
        separator.setObjectName("sidebar-separator")
        separator.setFixedHeight(1)
        self._layout.addWidget(separator)
        self._layout.addSpacing(18)
        self.error = FormFeedback()
        self._layout.addWidget(self.error)

    def show_command(self, caption: str, callback: Callable[[], None]) -> None:
        self._start()
        self.command = _command_button(caption, callback, "primary")
        self._layout.addWidget(self.command)

    def show_items(
        self, items: Sequence[SelectorItem], selected: Hashable, on_select: Callable[[Any], None],
    ) -> None:
        self._start()
        self._keys = [item.key for item in items]
        selector = self.selector = KeyDropDown()
        selector.setProperty("role", "workspace-selector")
        for index, item in enumerate(items):
            if not item.caption:
                selector.insertSeparator(index)
                continue
            selector.addItem(item.caption, item.key)
            model = selector.model()
            if not item.selectable and isinstance(model, QStandardItemModel):
                model.item(index).setFlags(Qt.ItemFlag.NoItemFlags)
        self.select(selected)
        self._layout.addWidget(selector)
        selector.currentIndexChanged.connect(lambda index: on_select(items[index].key))

    def select(self, key: Hashable) -> None:
        selector = self.selector
        assert selector is not None
        selector.blockSignals(True)
        selector.setCurrentIndex(self._keys.index(key))
        selector.blockSignals(False)

    def show_error(self, message: str) -> None:
        self.error.show_message(message)
