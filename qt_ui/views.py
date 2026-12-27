"""The view contract of shared screens built from Qt widgets."""
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QStandardItemModel
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from presentation.views import (
    CLOSE_CAPTION,
    COLLAPSE_FILTERS_CAPTION,
    EXPAND_FILTERS_CAPTION,
    RESET_FILTERS_CAPTION,
    AreaRhythm,
    Badges,
    Cell,
    CommandRole,
    Editor,
    Filter,
    Form,
    FormArea,
    NoticeTone,
    Page,
    PageForm,
    PageTabs,
    SelectorItem,
    SelectorView,
)
from qt_ui.controls import (
    CheckBox,
    CheckCaption,
    DisclosureButton,
    FoldButton,
    KeyDropDown,
    NumberField,
    OverflowMenu,
    PageTabWidget,
    Tabs,
    TextLabel,
    breaking_markup,
)
from qt_ui.dialogs import ModalWindow, choose_file, confirm_action
from qt_ui.focus_ring import set_focus_area
from qt_ui.form_style import (
    SECTION_SPACING,
    FormFeedback,
    FormPage,
    FormSection,
    HeadingRow,
    Notice,
    PageTitle,
    action_area,
    action_button,
    add_area_command,
    card_header,
    choice_row,
    clear_layout,
    content_card,
    discard_widget,
    entry_row,
    field_row,
    order_tab_stops,
    page_layout,
    table,
    table_cell,
    widget_cell,
)
from qt_ui.scrolling import ScrollArea

_SPACING = {"fields": 16, "groups": SECTION_SPACING, "options": 8}
_CARD_MENU = ("⋮", "Дії картки")
_PAGE_MENU = ("⋮", "Дії сторінки")


class _CommandRow:
    """Commands whose area leaves no gap while none of them is shown."""

    def __init__(self, area: QWidget, holder: QWidget):
        self.area = area
        self._holder = holder
        self._shown: set[QPushButton] = set()
        holder.hide()

    def add(self, button: QPushButton) -> "QtCommand":
        add_area_command(self.area, button)
        self.show(button, True)
        return QtCommand(button, self)

    def show(self, button: QPushButton, visible: bool) -> None:
        button.setVisible(visible)
        (self._shown.add if visible else self._shown.discard)(button)
        self._holder.setVisible(bool(self._shown))

    def remove(self, button: QPushButton) -> None:
        self.show(button, False)
        layout = self.area.layout()
        assert layout is not None
        layout.removeWidget(button)
        discard_widget(button)


class QtCommand:
    def __init__(self, button: QPushButton, row: _CommandRow):
        self.button = button
        self._row = row

    def set_enabled(self, enabled: bool) -> None:
        self.button.setEnabled(enabled)

    def set_visible(self, visible: bool) -> None:
        self._row.show(self.button, visible)

    def set_caption(self, caption: str) -> None:
        self.button.setText(caption)

    def remove(self) -> None:
        self._row.remove(self.button)


def drop_focus(content: QWidget) -> None:
    """Leave no control focused before a focused one inside the content goes away.

    Qt would move the focus to another control and scroll the page to it.
    """
    focused = content.window().focusWidget()
    if focused is not None and (focused is content or content.isAncestorOf(focused)):
        focused.clearFocus()


class QtStillCommand(QtCommand):
    """A button that loses its focus when it is disabled, hidden or removed."""

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            drop_focus(self.button)
        super().set_enabled(enabled)

    def set_visible(self, visible: bool) -> None:
        if not visible:
            drop_focus(self.button)
        super().set_visible(visible)

    def remove(self) -> None:
        drop_focus(self.button)
        super().remove()


class QtCommandGroup:
    def __init__(self, area: QWidget):
        self.area = area
        self._row = _CommandRow(area, area)

    def add(
        self, caption: str, callback: Callable[[], None], *, role: CommandRole = "secondary",
    ) -> QtStillCommand:
        button = _command_button(caption, callback, role)
        self._row.add(button)
        return QtStillCommand(button, self._row)

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            drop_focus(self.area)
        self.area.setEnabled(enabled)


class QtText:
    def __init__(self, label: TextLabel):
        self.label = label

    def set_text(self, text: str) -> None:
        if isinstance(self.label, (Notice, _LinkLabel)):
            self.label.show_text(text)
        else:
            self.label.setText(text)

    def set_visible(self, visible: bool) -> None:
        self.label.setVisible(visible)


class _LinkLabel(TextLabel):
    """A text in which one address opens the browser."""

    def __init__(self, link: str):
        super().__init__()
        self._link = link
        self.setOpenExternalLinks(True)

    def show_text(self, text: str) -> None:
        linked = self._link in text
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
            if linked else Qt.TextInteractionFlag.NoTextInteraction
        )
        self.setAccessibleName(text)
        if not linked:
            self.setText(text)
            return
        around = (breaking_markup(part) for part in text.split(self._link))
        self.show_markup(f'<a href="{self._link}">{breaking_markup(self._link)}</a>'.join(around), text)


def _status_text() -> QtText:
    label = TextLabel(role="form-status")
    label.hide()
    return QtText(label)


def _command_button(caption: str, run: Callable[[], None], role: CommandRole) -> QPushButton:
    return action_button(caption, run, None if role == "secondary" else role)


def _badge_cell(cell: Badges) -> QWidget:
    marks = QWidget()
    layout = QVBoxLayout(marks)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    for caption in cell.captions:
        layout.addWidget(TextLabel(caption, role="status-badge", tone="neutral"), 0, Qt.AlignmentFlag.AlignLeft)
    return widget_cell(marks)


def _table_cells(row: Sequence[Cell], *, header: bool, numeric_columns: Sequence[int]) -> list[QWidget]:
    return [
        _badge_cell(value) if isinstance(value, Badges)
        else table_cell(value, header=header, numeric=column in numeric_columns)
        for column, value in enumerate(row)
    ]


def _text_table(
    headers: Sequence[str], rows: Iterable[Sequence[str]], *,
    numeric_columns: Sequence[int], expanding_columns: Sequence[int],
) -> QWidget:
    if headers:
        cells = [
            cell for index, row in enumerate((headers, *rows))
            for cell in _table_cells(row, header=index == 0, numeric_columns=numeric_columns)
        ]
        return table(len(headers), cells, expanding=expanding_columns)
    records = list(rows)
    return table(len(records[0]), [
        table_cell(value, header=column == 0, numeric=column in numeric_columns)
        for row in records for column, value in enumerate(row)
    ], expanding=expanding_columns)


class QtFormArea:
    """Form content inside a form section."""

    def __init__(self, section: FormSection, holder: QWidget | None = None):
        self.section = section
        self._holder = holder or section.widget

    def _add_label(self, label: TextLabel) -> QtText:
        self.section.add(label)
        return QtText(label)

    def add_text(self, text: str, *, link: str | None = None) -> QtText:
        added = self._add_label(TextLabel() if link is None else _LinkLabel(link))
        added.set_text(text)
        return added

    def add_status(self) -> QtText:
        status = _status_text()
        self.section.add(status.label)
        return status

    def add_commands(self) -> QtCommandGroup:
        area = action_area()
        self.section.add(area)
        return QtCommandGroup(area)

    def add_heading(self, text: str) -> None:
        self.section.add(card_header(text))

    def add_notice(self, text: str = "", *, tone: NoticeTone = "warning") -> QtText:
        notice = self._add_label(Notice("prompt" if tone == "warning" else "form-error"))
        notice.set_text(text)
        return notice

    def add_command(self, caption: str, callback: Callable[[], None]) -> QtCommand:
        area = action_area()
        self.section.add(area)
        return _CommandRow(area, area).add(action_button(caption, callback))

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self.section.add(_text_table(
            headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        ))

    def add_section(self, title: str | None = None, *, rhythm: AreaRhythm = "fields") -> "QtFormArea":
        nested = FormSection(title, spacing=_SPACING[rhythm])
        self.section.add(nested.widget)
        return QtFormArea(nested)

    def set_visible(self, visible: bool) -> None:
        self._holder.setVisible(visible)

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            drop_focus(self.section.widget)
        self.section.widget.setEnabled(enabled)

    def clear(self) -> None:
        self.section.clear()


class _QtForm(Form):
    """Fields of a form, addressed by their keys, and its footer commands."""

    page: FormPage

    def _start_fields(self) -> None:
        self.entries: dict[Hashable, QLineEdit] = {}
        self.choices: dict[Hashable, KeyDropDown] = {}
        self.numbers: dict[Hashable, NumberField] = {}
        self.checks: dict[Hashable, CheckBox] = {}
        self.save: QPushButton | None = None
        self._empty_hints: dict[Hashable, TextLabel] = {}

    def _fields_changed(self) -> None:
        """Put the controls into the order of reading after one was added."""
        raise NotImplementedError

    def _section(self, area: FormArea | None) -> FormSection:
        assert isinstance(area, QtFormArea)
        return area.section

    def entry(
        self, key: Hashable, caption: str, initial: object = "", *,
        area: FormArea | None = None, read_only: bool = False, field_key: str | None = None,
        hint: str | None = None, digits: bool = False,
    ) -> QLineEdit:
        entry = entry_row(self._section(area), caption, initial, hint=hint)
        entry.setReadOnly(read_only)
        if digits:
            entry.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)
        self.entries[key] = entry
        if field_key is not None:
            self._field_keys[field_key] = key
        self._fields_changed()
        return entry

    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None, empty: str | None = None, hint: str | None = None,
    ) -> KeyDropDown:
        control = self.choices[key] = KeyDropDown()
        explanation = self._empty_hints[key] = TextLabel(
            empty or f"Немає доступних варіантів: {caption.lower()}", role="value-label",
        )
        slot = QWidget()
        layout = QVBoxLayout(slot)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(control)
        layout.addWidget(explanation)
        field_row(self._section(area), caption, slot, hint=hint, named=control)
        self.replace_choices(key, items, selected)
        self._fields_changed()
        return control

    def replace_choices(self, key: Hashable, items: Iterable[tuple[Hashable, str]], selected: Hashable) -> None:
        control = self.choices[key]
        control.replace_choices(items, selected)
        control.setVisible(control.count() > 0)
        self._empty_hints[key].setVisible(control.count() == 0)

    def set_text(self, key: Hashable, text: str) -> None:
        entry = self.entries[key]
        entry.blockSignals(True)
        entry.setText(text)
        entry.blockSignals(False)

    def set_caption(self, key: Hashable, caption: str) -> None:
        control = self._control(key)
        label = next(label for label in self.page.findChildren(TextLabel) if label.buddy() is control)
        label.setText(caption)
        control.setAccessibleName(caption)

    def on_enter(self, key: Hashable, callback: Callable[[], None]) -> None:
        self.entries[key].returnPressed.connect(callback)

    def select(self, key: Hashable, selected: Hashable) -> None:
        control = self.choices[key]
        index = control.index_of(selected)
        if index >= 0:
            control.blockSignals(True)
            control.setCurrentIndex(index)
            control.blockSignals(False)

    def check(self, key: Hashable, caption: str, checked: bool, *, area: FormArea | None = None) -> None:
        control = self.checks[key] = CheckBox()
        control.setChecked(checked)
        control.setProperty("role", "field")
        field_row(self._section(area), caption, control)
        self._fields_changed()

    def option(self, key: Hashable, caption: str, checked: bool = False, *, area: FormArea | None = None) -> None:
        control = self.checks[key] = CheckBox()
        control.setChecked(checked)
        control.setAccessibleName(caption)
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(0)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(CheckCaption(caption, control), 1)
        set_focus_area(row)
        self._section(area).add(row)
        self._fields_changed()

    def set_checked(self, key: Hashable, checked: bool) -> None:
        control = self.checks[key]
        control.blockSignals(True)
        control.setChecked(checked)
        control.blockSignals(False)

    def number(self, key: Hashable, caption: str, *, lower: int, upper: int) -> None:
        control = NumberField(lower, upper)
        field_row(self._section(None), caption, control)
        self.numbers[key] = control
        self._fields_changed()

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

    def selected(self, key: Hashable) -> Any:
        return self.choices[key].get_selected_key()

    def checked(self, key: Hashable) -> bool:
        return self.checks[key].isChecked()

    def value(self, key: Hashable) -> int:
        control = self.numbers[key]
        control.interpretText()
        return control.value()

    def take(self, key: Hashable) -> Any:
        if key in self.choices:
            return self.choices.pop(key).get_selected_key()
        if key in self.checks:
            return self.checks.pop(key).isChecked()
        return self.entries.pop(key).text()

    def _control(self, key: Hashable) -> QWidget:
        fields: tuple[Mapping[Hashable, QWidget], ...] = (self.entries, self.choices, self.checks, self.numbers)
        return next(controls[key] for controls in fields if key in controls)

    def set_enabled(self, key: Hashable, enabled: bool) -> None:
        self._control(key).setEnabled(enabled)

    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        if key in self.numbers:
            self.numbers[key].valueChanged.connect(lambda _value: callback())
        elif key in self.choices:
            self.choices[key].currentIndexChanged.connect(lambda _index: callback())
        elif key in self.checks:
            self.checks[key].toggled.connect(lambda _checked: callback())
        else:
            self.entries[key].textChanged.connect(lambda _text: callback())

    def _add_footer(self) -> None:
        self.actions = self.page.add_actions(())
        self._commands = _CommandRow(self.actions, self.actions)

    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> QtCommand:
        self.save = _command_button(caption, callback, role)
        command = self._commands.add(self.save)
        self._fields_changed()
        return command


class QtEditor(_QtForm, Editor):
    def __init__(self, title: str, on_success: Callable[[], None], parent: QWidget, *,
                 dismiss: str | None = CLOSE_CAPTION):
        Editor.__init__(self, on_success)
        self.window = ModalWindow(title, parent)
        self._open = False
        self.window.finished.connect(lambda _result: self._mark_closed())
        self.page = FormPage(title)
        self.error = FormFeedback()
        self.page.add_widget(self.error)
        self._body = QtFormArea(self.page.add_section())
        self._start_fields()
        self._add_footer()
        if dismiss is not None:
            self._commands.add(action_button(dismiss, self.close))
        self.window.add_view(self.page)

    @property
    def body(self) -> QtFormArea:
        return self._body

    def add_section(self, title: str, description: str | None = None) -> QtFormArea:
        return QtFormArea(self.page.add_section(title, description, before=self.actions))

    def _section(self, area: FormArea | None) -> FormSection:
        return self._body.section if area is None else super()._section(area)

    def _fields_changed(self) -> None:
        self._order_controls()

    def show_error(self, message: str, *, focus: Hashable | None = None) -> None:
        self.error.show_message(message, focus=None if focus is None else self._control(focus))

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
        for stop in self._order_controls():
            if stop.isVisibleTo(self.window) and stop.isEnabled():
                stop.setFocus()
                break
        self.window.present()

    def close(self) -> None:
        self.window.close_form()

    def _mark_closed(self) -> None:
        self._open = False


class QtCard:
    """A record card that shows its menu and its commands once it has any."""

    def __init__(self, page: "QtPage", title: str | None, *, compact: bool = False, long_menu: bool = False):
        self._page = page
        self._long_menu = long_menu
        self.widget, self._layout = content_card()
        self._header = card_header(title or "")
        if title is not None:
            self._layout.addWidget(self._header)
            if not compact:
                self._space_header(6, 7)
        self._menu: OverflowMenu | None = None
        self._commands: QWidget | None = None

    def _space_header(self, above: int, below: int) -> None:
        """A title alone has the space of a section heading; a menu brings its own height."""
        self._header.setContentsMargins(0, above, 0, below)

    def add_text(self, text: str, *, strong: bool = False) -> None:
        self._layout.addWidget(TextLabel(text, role="section-title" if strong else None))

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary", label: str | None = None,
    ) -> None:
        if self._commands is None:
            self._commands = action_area()
            self._layout.addWidget(self._commands)
        button = _command_button(caption, lambda: self._page.invoke(callback), role)
        if label is not None:
            button.setAccessibleName(label)
        add_area_command(self._commands, button)
        self._page.controls[key] = button

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
        enabled: bool = True,
    ) -> None:
        self._page.controls[key] = self._open_menu().add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive, enabled=enabled,
        )

    def _open_menu(self) -> OverflowMenu:
        if self._menu is None:
            self._menu = OverflowMenu(*_CARD_MENU, scrollable=self._long_menu)
            header = self._header.layout()
            assert header is not None
            header.addWidget(self._menu)
            self._space_header(0, 0)
        return self._menu

    def add_menu_separator(self) -> None:
        self._open_menu().add_separator()

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self._layout.addWidget(_text_table(
            headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        ))


class QtTable:
    """A table whose last column holds the commands or the menu of each row."""

    def __init__(
        self, page: "QtPage | QtPageForm", headers: Sequence[str], rows: Iterable[Sequence[Cell]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ):
        self._page = page
        self._commands: list[QHBoxLayout] = []
        self._menus: dict[int, OverflowMenu] = {}
        self._row_commands: dict[int, QtCommandGroup] = {}
        self.keys: list[Hashable] = []
        cells: list[QWidget] = [*_table_cells(headers, header=True, numeric_columns=numeric_columns)]
        for row in rows:
            cells += _table_cells(row, header=False, numeric_columns=numeric_columns)
            if len(row) == len(headers):
                continue
            commands = QFrame()
            commands.setProperty("role", "table-commands")
            layout = QHBoxLayout(commands)
            layout.setContentsMargins(0, 0, 0, 0)
            self._commands.append(layout)
            cells.append(commands)
        self.widget = table(len(headers), cells, expanding=expanding_columns)

    def _keep(self, key: Hashable, command: QPushButton) -> None:
        self._page.controls[key] = command
        self.keys.append(key)

    def add_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, label: str,
    ) -> None:
        command = action_button(caption, lambda: self._page.invoke(callback))
        command.setAccessibleName(label)
        self._commands[row].addWidget(command)
        self._keep(key, command)

    def add_menu_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        destructive: bool = False,
    ) -> None:
        if row not in self._menus:
            self._menus[row] = OverflowMenu(*_PAGE_MENU)
            self._commands[row].addWidget(self._menus[row])
        self._keep(key, self._menus[row].add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive,
        ))

    def add_row_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], None], *,
        role: CommandRole = "secondary",
    ) -> QtStillCommand:
        if row not in self._row_commands:
            area = action_area()
            self._commands[row].addWidget(widget_cell(area))
            self._row_commands[row] = QtCommandGroup(area)
        command = self._row_commands[row].add(caption, callback, role=role)
        self._keep(key, command.button)
        return command


class _QtRecords:
    """A text or a table that replaces the previous one below its heading."""

    def __init__(self, page: "QtPage | QtPageForm", heading: QWidget, *, spacing: int):
        self._page = page
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)
        self._layout.addWidget(heading)
        self._content = QWidget()
        self._shown = QVBoxLayout(self._content)
        self._shown.setContentsMargins(0, 0, 0, 0)
        self._table: QtTable | None = None

    def _replace(self, content: QWidget) -> None:
        clear_layout(self._shown)
        for key in self._table.keys if self._table is not None else ():
            del self._page.controls[key]
        self._table = None
        self._shown.addWidget(content)

    def show_text(self, text: str) -> None:
        self._replace(TextLabel(text))

    def show_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[Cell]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> QtTable:
        table = QtTable(
            self._page, headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        )
        self._replace(table.widget)
        self._table = table
        return table


class QtRecords(_QtRecords):
    """Records of a page form; their commands lose the focus when they go away."""

    def __init__(self, form: "QtPageForm", title: str):
        super().__init__(form, TextLabel(title, role="section-title"), spacing=8)
        self._form = form
        self._layout.addWidget(self._content)

    def _replace(self, content: QWidget) -> None:
        drop_focus(self._content)
        super()._replace(content)
        self._form._fields_changed()

    def set_visible(self, visible: bool) -> None:
        self.widget.setVisible(visible)

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            drop_focus(self._content)
        self._content.setEnabled(enabled)


class QtListing(_QtRecords):
    def __init__(self, page: "QtPage", title: str, *, expanded: bool, on_expanded: Callable[[bool], None]):
        super().__init__(page, card_header(title), spacing=16)
        self._filter_controls = page.filters
        self._filters = FormSection()
        folding = QVBoxLayout()
        folding.setSpacing(0)
        self.expander = FoldButton(expanded=expanded)
        folding.addWidget(self.expander, 0, Qt.AlignmentFlag.AlignLeft)
        folding.addWidget(self._filters.widget)
        self._layout.addLayout(folding)
        self._filters.widget.setVisible(expanded)
        self.expander.toggled.connect(self._filters.widget.setVisible)
        self.expander.toggled.connect(on_expanded)
        self._layout.addWidget(self._content)

    def add_filter(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable,
        on_change: Callable[[Any], None],
    ) -> None:
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(self._filters, caption, control)
        control.currentIndexChanged.connect(lambda _index: on_change(control.get_selected_key()))
        self._filter_controls[key] = control

    def set_filters_caption(self, caption: str) -> None:
        self.expander.setText(caption)


class _CardPanel:
    def __init__(self, page: "QtPage", *, top_margin: int = 0):
        self._page = page
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, top_margin, 0, 0)
        self._layout.setSpacing(24)
        self._layout.addStretch(1)

    def _add(self, child: QWidget) -> None:
        self._layout.insertWidget(self._layout.count() - 1, child)

    def add_text(self, text: str) -> None:
        self._add(TextLabel(text))

    def add_card(self, title: str, *, compact: bool = False) -> QtCard:
        card = QtCard(self._page, title, compact=compact)
        self._add(card.widget)
        return card


class QtFilteredCards(_CardPanel):
    """Cards below a card of filters; its toggle and reset command are native."""

    def __init__(
        self, page: "QtPage", title: str, filters: Sequence[Filter], on_change: Callable[[str, str], None],
    ):
        super().__init__(page)
        self.filters, layout = content_card()
        header = QHBoxLayout()
        header.setSpacing(16)
        status = QHBoxLayout()
        status.setSpacing(8)
        self._count = TextLabel(role="filter-count")
        self._summary = TextLabel(role="value-label")
        for label in (TextLabel(title, role="card-title"), self._count):
            status.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        status.addWidget(self._summary, 1)
        header.addLayout(status, 1)
        layout.addLayout(header)

        fields = QWidget()
        columns = QHBoxLayout(fields)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(16)
        controls: list[tuple[KeyDropDown, str]] = []
        for item in filters:
            column = FormSection()
            columns.addWidget(column.widget, 1)
            control = KeyDropDown()
            control.replace_choices(item.items, item.selected)
            choice_row(column, item.caption, control)
            control.currentIndexChanged.connect(
                lambda _index, key=item.key, control=control: on_change(key, control.get_selected_key()),
            )
            controls.append((control, item.items[0][0]))
            page.filters[item.key] = control
        fields.hide()
        layout.addWidget(fields)

        def reset() -> None:
            for control, everything in controls:
                control.setCurrentIndex(control.index_of(everything))

        self._reset = action_button(RESET_FILTERS_CAPTION, reset)
        toggle = DisclosureButton(EXPAND_FILTERS_CAPTION, COLLAPSE_FILTERS_CAPTION)
        toggle.toggled.connect(fields.setVisible)
        header.addWidget(action_area((self._reset, toggle)), 0, Qt.AlignmentFlag.AlignVCenter)

    def set_summary(self, count: str, summary: str, *, active: bool) -> None:
        self._count.setText(count)
        self._summary.setText(summary)
        self._reset.setEnabled(active)

    def clear(self) -> None:
        clear_layout(self._layout)
        self._layout.addStretch(1)


class QtPage(Page):
    """A page that scrolls by itself, or one embedded in a page that does."""

    def __init__(self, *, embedded: bool = False) -> None:
        content = QWidget()
        self._layout = page_layout(content)
        self.widget: QWidget = content
        if embedded:
            self._layout.setContentsMargins(0, 0, 0, 0)
        else:
            self.widget = ScrollArea(content)
        self.dialogs: list[QtEditor] = []
        self.controls: dict[Hashable, QPushButton] = {}
        self.filters: dict[Hashable, KeyDropDown] = {}
        self.tabs: Tabs | None = None

    def start(self, title: str, *, parent_title: str | None = None) -> None:
        clear_layout(self._layout)
        self.controls = {}
        self.filters = {}
        self.tabs = None
        self._menu: OverflowMenu | None = None
        self._heading = HeadingRow(PageTitle(title, parent_title))
        heading = self._heading_layout()
        heading.addLayout(self._heading)
        # Feedback and texts about the whole page follow each other without a gap.
        self._open_content = QWidget()
        self._open_texts = QVBoxLayout(self._open_content)
        self._open_texts.setContentsMargins(0, 0, 0, 0)
        self._open_texts.setSpacing(0)
        self.error = FormFeedback(inset=35)
        self._open_texts.addWidget(self.error)
        heading.addWidget(self._open_content)
        self._open_content.hide()
        self._layout.addStretch(1)

    def _heading_layout(self) -> QVBoxLayout:
        """The layout of the title and the texts about the page."""
        return self._layout

    def _add(self, child: QWidget) -> None:
        self._layout.insertWidget(self._layout.count() - 1, child)

    def add_text(self, text: str) -> None:
        self._open_texts.addWidget(TextLabel(text))
        self._open_content.show()

    def add_heading(self, text: str) -> None:
        self._add(card_header(text))

    def add_card(
        self, title: str | None = None, *, compact: bool = False, long_menu: bool = False,
    ) -> QtCard:
        card = QtCard(self, title, compact=compact, long_menu=long_menu)
        self._add(card.widget)
        return card

    def add_progress(self, completed: int, total: int, caption: str) -> None:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        text = TextLabel(caption, role="progress")
        text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        bar = QProgressBar()
        bar.setRange(0, total)
        bar.setValue(completed)
        bar.setTextVisible(False)
        bar.setAccessibleName(caption)
        layout.addWidget(text)
        layout.addWidget(bar)
        self._add(widget)

    def add_step(
        self, key: Hashable, title: str, description: str, *, status: str, done: bool,
        caption: str, callback: Callable[[], Editor | None],
    ) -> None:
        card, layout = content_card(spacing=8)
        layout.addWidget(card_header(title, TextLabel(status, role="status-badge", tone="paid" if done else "neutral")))
        layout.addWidget(TextLabel(description))
        layout.addWidget(self._command_area(key, caption, callback, "secondary"))
        self._add(card)

    def _command_area(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], role: CommandRole,
    ) -> QWidget:
        button = self.controls[key] = _command_button(caption, lambda: self.invoke(callback), role)
        area = action_area((button,))
        area.setContentsMargins(0, 16, 0, 0)
        return area

    def add_body_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        self._add(self._command_area(key, caption, callback, role))

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *, expanding_columns: Sequence[int] = (),
    ) -> QtTable:
        table = QtTable(self, headers, rows, expanding_columns=expanding_columns)
        self._add(table.widget)
        return table

    def add_listing(self, title: str, *, expanded: bool, on_expanded: Callable[[bool], None]) -> QtListing:
        listing = QtListing(self, title, expanded=expanded, on_expanded=on_expanded)
        self._add(listing.widget)
        return listing

    def add_filtered_cards(
        self, title: str, filters: Sequence[Filter], on_change: Callable[[str, str], None],
    ) -> QtFilteredCards:
        cards = QtFilteredCards(self, title, filters, on_change)
        self._add(cards.filters)
        self._add(cards.widget)
        return cards

    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[_CardPanel, ...]:
        tabs = self.tabs = Tabs()
        panels = tuple(_CardPanel(self, top_margin=24) for _title in titles)
        for title, panel in zip(titles, panels):
            tabs.addTab(panel.widget, title)
        tabs.setCurrentIndex(selected)
        tabs.currentChanged.connect(on_select)
        self._add(tabs)
        return panels

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary", enabled: bool = True,
    ) -> None:
        button = _command_button(caption, lambda: self.invoke(callback), role)
        button.setEnabled(enabled)
        self._heading.add_command(button)
        self.controls[key] = button

    def add_menu_command(self, key: Hashable, caption: str, callback: Callable[[], Editor | None]) -> None:
        if self._menu is None:
            self._menu = OverflowMenu(*_PAGE_MENU)
            self._heading.add_command(self._menu)
        self.controls[key] = self._menu.add_action(caption, lambda: self.invoke(callback))

    def new_editor(
        self, title: str, on_success: Callable[[], None], *, dismiss: str | None = CLOSE_CAPTION,
        over: Editor | None = None,
    ) -> QtEditor:
        assert over is None or isinstance(over, QtEditor)
        parent = self.widget.window() if over is None else over.window
        editor = QtEditor(title, on_success, parent, dismiss=dismiss)
        self.dialogs.append(editor)
        return editor

    def show_error(self, message: str) -> None:
        self._open_content.show()
        self.error.show_message(message)

    def clear_error(self) -> None:
        self.error.clear_message()
        self._open_content.setVisible(self._open_texts.count() > 1)


class QtFeedback:
    def __init__(self, form: _QtForm):
        self._form = form
        self.native = FormFeedback(inset=35)

    def set_text(self, text: str) -> None:
        if not text:
            self.native.clear_message()
        elif text != self.native.text():
            self.native.show_text(text)

    def show(self, text: str, *, focus: Hashable | None = None) -> None:
        self.native.show_message(text, focus=None if focus is None else self._form._control(focus))


class QtPageForm(_QtForm, PageForm):
    """Fields in cards on a page that scrolls by itself."""

    def __init__(self) -> None:
        PageForm.__init__(self)
        self.page = FormPage(modal=False)
        self.widget: QWidget = self.page
        self.controls: dict[Hashable, QPushButton] = {}
        self._start_fields()
        self.actions: QWidget | None = None
        self._after_status = False
        self._ordering = QTimer(self.page)
        self._ordering.setSingleShot(True)
        self._ordering.setInterval(0)
        self._ordering.timeout.connect(self._order_controls)

    def _order_controls(self) -> None:
        content = self.page.widget()
        assert content is not None
        order_tab_stops(content)

    def _fields_changed(self) -> None:
        # Controls arrive in groups, and one order of all of them is enough.
        self._ordering.start()

    def start(self, title: str) -> None:
        self._append(PageTitle(title), 0)

    def _append(self, child: QWidget, margin: int) -> None:
        self.page.add_widget(child, margin, before=self.actions)
        self._after_status = False

    def add_section(self, title: str, description: str | None = None) -> QtFormArea:
        self._after_status = False
        section = self.page.add_section(title, description, before=self.actions)
        return QtFormArea(section, section.widget.parentWidget())

    def add_text(self, text: str) -> None:
        self._append(TextLabel(text), 0)

    def add_status(self) -> QtText:
        status = _status_text()
        self._append(status.label, 16)
        self._after_status = True
        return status

    def add_feedback(self, area: FormArea | None = None) -> QtFeedback:
        error = QtFeedback(self)
        if area is None:
            self._append(error.native, 16 if self._after_status else 24)
        else:
            self._section(area).add(error.native)
        return error

    def add_records(self, title: str) -> QtRecords:
        records = QtRecords(self, title)
        self._append(records.widget, 24)
        return records

    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> QtCommand:
        if self.actions is None:
            self._add_footer()
        return super().add_command(caption, callback, role)

    def invoke(self, callback: Callable[[], Any]) -> None:
        """Run a command of a table row; each one reports its own failure."""
        callback()

    def confirm(
        self, title: str, details: Sequence[str], caption: str, run: Callable[[], None], *,
        destructive: bool = False,
    ) -> None:
        confirm_action(self.widget.window(), title, details, caption, run, destructive=destructive)

    def choose_file(
        self, title: str, chosen: Callable[[Path], None], failed: Callable[[str], None], *,
        save_as: str | None = None,
    ) -> None:
        path = choose_file(self.widget.window(), title, save_as=save_as)
        if path is not None:
            chosen(path)

    def open_address(self, url: str) -> bool:
        return QDesktopServices.openUrl(QUrl(url))


class _TabbedPage(QtPage):
    """A page behind a tab: its text follows the heading closely and it always opens at its top."""

    def start(self, title: str, *, parent_title: str | None = None) -> None:
        super().start(title, parent_title=parent_title)
        assert isinstance(self.widget, ScrollArea)
        self.widget.verticalScrollBar().setValue(0)

    def _heading_layout(self) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(8)
        self._layout.addLayout(layout)
        return layout


class QtPageTabs(PageTabs):
    def __init__(self) -> None:
        self.widget = PageTabWidget()
        self._pages: dict[str, QtPage] = {}

    @property
    def pages(self) -> Mapping[str, QtPage]:
        return self._pages

    def add_page(self, key: str, title: str) -> QtPage:
        page = self._pages[key] = _TabbedPage()
        self.widget.addTab(page.widget, title)
        return page

    def show(self, key: str) -> None:
        self.widget.setCurrentWidget(self._pages[key].widget)


class QtSelectorView(SelectorView):
    """The household selector as a drop-down whose unavailable rows cannot be chosen."""

    def __init__(self) -> None:
        self.widget = QWidget()
        self._layout = QVBoxLayout(self.widget)
        self._layout.setContentsMargins(0, 5, 0, 0)
        self._layout.setSpacing(0)
        self.selector: KeyDropDown | None = None
        self.command: QPushButton | None = None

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
        selector = self.selector = KeyDropDown()
        selector.setProperty("role", "workspace-selector")
        for index, item in enumerate(items):
            if not item.caption:
                selector.add_separator()
                continue
            selector.add_choice(item.key, item.caption)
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
        selector.setCurrentIndex(selector.index_of(key))
        selector.blockSignals(False)

    def show_error(self, message: str) -> None:
        self.error.show_message(message)
