"""The view contract of shared screens built from GTK controls."""
from collections.abc import Callable, Hashable, Iterable, Sequence
from typing import Any
from weakref import ref

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from gtk_ui.controls import KeyDropDown, OverflowMenu, button, label
from gtk_ui.dialogs import ModalWindow
from gtk_ui.form_style import (
    FormPage,
    actions,
    card_header,
    choice_row,
    component_count_spinner,
    content_card,
    details_table,
    entry_row,
    feedback,
    field_row,
    heading_row,
    padded,
    section,
    show_error,
)
from presentation.views import (
    CLOSE_CAPTION,
    CommandRole,
    Editor,
    FormArea,
    Page,
    SelectorItem,
    SelectorView,
)


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class GtkFormArea:
    """Form content inside a native section."""

    def __init__(self, native: Any):
        self.native = native

    def add_text(self, text: str) -> None:
        self.native.append(label(text))

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self.native.append(details_table(
            headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        ))

    def add_section(self, title: str | None = None) -> "GtkFormArea":
        nested = section(title)
        self.native.append(nested)
        return GtkFormArea(nested)

    def clear(self) -> None:
        self.native.clear()


class GtkEditor(Editor):
    def __init__(
        self, title: str, on_success: Callable[[], None], parent: Any = None, *, dismiss: str | None = CLOSE_CAPTION,
    ):
        super().__init__(on_success)
        self.window = ModalWindow(title=title, transient_for=parent)
        self.page = FormPage(title, modal=True)
        self.window.set_child(self.page.widget)
        self.error = feedback()
        self.page.body.append(self.error)
        self.box = self.page.add_section()
        self._body = GtkFormArea(self.box)
        self.entries: dict[Hashable, Any] = {}
        self.choices: dict[Hashable, Any] = {}
        self.numbers: dict[Hashable, Any] = {}
        # The last added command.
        self.save: Any = None
        self.actions = self.page.add_actions()
        if dismiss is None:
            self.actions.set_visible(False)
        else:
            button(self.actions, dismiss, self.close)

    @property
    def body(self) -> GtkFormArea:
        return self._body

    def _section(self, area: FormArea | None) -> Any:
        if area is None:
            return self.box
        assert isinstance(area, GtkFormArea)
        return area.native

    def entry(
        self, key: Hashable, caption: str, initial: object = "", *,
        area: FormArea | None = None, read_only: bool = False,
    ) -> Any:
        entry = entry_row(self._section(area), caption, initial)
        entry.set_editable(not read_only)
        self.entries[key] = entry
        return entry

    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None,
    ) -> Any:
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(self._section(area), caption, control, f"Немає доступних варіантів: {caption.lower()}")
        self.choices[key] = control
        return control

    def number(self, key: Hashable, caption: str, *, lower: int, upper: int) -> None:
        control = component_count_spinner()
        control.set_range(lower, upper)
        control.set_value(lower)
        field_row(self.box, caption, control)
        self.numbers[key] = control

    def raise_limit(self, key: Hashable, upper: int) -> None:
        adjustment = self.numbers[key].get_adjustment()
        adjustment.set_upper(max(adjustment.get_upper(), upper))

    def text(self, key: Hashable) -> str:
        return self.entries[key].get_text()

    def key(self, key: Hashable) -> Any:
        value = self.choices[key].get_selected_key()
        if value is None:
            raise ValueError("Спочатку додайте необхідні дані для вибору")
        return value

    def value(self, key: Hashable) -> int:
        return self.numbers[key].get_value_as_int()

    def take(self, key: Hashable) -> str:
        return self.entries.pop(key).get_text()

    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        if key in self.numbers:
            self.numbers[key].connect("value-changed", lambda _control: callback())
        else:
            self.entries[key].connect("changed", lambda _entry: callback())

    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> Any:
        self.actions.set_visible(True)
        self.save = button(self.actions, caption, callback, f"btn-{role}")
        return self.save

    def show_error(self, message: str) -> None:
        show_error(self.error, message)

    def clear_error(self) -> None:
        self.error.set_text("")

    @property
    def is_open(self) -> bool:
        return self.window.get_visible()

    def present(self) -> None:
        self.window.present()

    def close(self) -> None:
        self.window.destroy()


class _OpenContent(Gtk.Box):
    """Only visible page feedback or identity participates in page spacing."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._visibility_handlers = {}
        self.set_visible(False)

    def _sync_visibility(self, *_args):
        child = self.get_first_child()
        visible = False
        while child is not None:
            visible = visible or child.get_visible()
            child = child.get_next_sibling()
        self.set_visible(visible)

    def append(self, child):
        super().append(child)
        self._visibility_handlers[child] = child.connect("notify::visible", self._sync_visibility)
        self._sync_visibility()

    def remove(self, child):
        child.disconnect(self._visibility_handlers.pop(child))
        super().remove(child)
        self._sync_visibility()


class GtkCard:
    """A record card that shows its menu and its commands once it has any."""

    def __init__(self, page: "GtkPage", title: str):
        self._page = page
        self.native = content_card()
        self._header = card_header(title)
        self._space_header(6, 7)
        self.native.append(self._header)
        self._menu: OverflowMenu | None = None
        self._commands: Any = None

    def _space_header(self, above: int, below: int) -> None:
        """A title alone has the space of a section heading; a menu brings its own height."""
        title = self._header.get_first_child()
        title.set_margin_top(above)
        title.set_margin_bottom(below)

    def add_text(self, text: str) -> None:
        self.native.append(label(text))

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        if self._commands is None:
            self._commands = actions()
            self._commands.set_margin_top(0)
            self.native.append(self._commands)
        self._page.controls[key] = button(
            self._commands, caption, lambda: self._page.invoke(callback), f"btn-{role}",
        )

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
    ) -> None:
        if self._menu is None:
            self._menu = OverflowMenu(card=True)
            self._header.append(self._menu)
            self._space_header(0, 0)
        self._page.controls[key] = self._menu.add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive,
        )


class _TabPanel:
    def __init__(self, page: "GtkPage"):
        self._page = page
        self.native = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.native.set_margin_top(24)

    def add_text(self, text: str) -> None:
        self.native.append(label(text))

    def add_card(self, title: str) -> GtkCard:
        card = GtkCard(self._page, title)
        self.native.append(card.native)
        return card


class GtkPage(Page):
    def __init__(self):
        self.box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 24)
        self.box.set_spacing(24)
        self.widget = Gtk.ScrolledWindow()
        self.widget.set_child(self.box)
        self.dialogs: list[GtkEditor] = []
        self.controls: dict[Hashable, Any] = {}
        self.tabs: Any = None

    def start(self, title: str, *, parent_title: str | None = None) -> None:
        clear(self.box)
        self.controls = {}
        self.tabs = None
        self._commands = actions()
        self.box.append(heading_row(label(title), self._commands, parent_title=parent_title))
        self.content = _OpenContent()
        self.box.append(self.content)
        self.error = feedback()
        self.content.append(self.error)

    def add_text(self, text: str) -> None:
        self.content.append(label(text))

    def add_card(self, title: str) -> GtkCard:
        card = GtkCard(self, title)
        self.box.append(card.native)
        return card

    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[_TabPanel, ...]:
        tabs = self.tabs = Gtk.Notebook()
        tabs.set_show_border(False)
        tabs.add_css_class("meter-notebook")
        self.box.append(tabs)
        panels = tuple(_TabPanel(self) for _title in titles)
        for title, panel in zip(titles, panels):
            tabs.append_page(panel.native, Gtk.Label(label=title))
        tabs.set_current_page(selected)

        def switched(notebook, _page, index):
            # A replaced notebook reports its tabs once more while it goes away.
            if notebook is self.tabs:
                on_select(index)

        tabs.connect("switch-page", switched)
        return panels

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        self.controls[key] = button(self._commands, caption, lambda: self.invoke(callback), f"btn-{role}")

    def new_editor(self, title: str, on_success: Callable[[], None], *, dismiss: str = CLOSE_CAPTION) -> GtkEditor:
        return self._own(GtkEditor(title, on_success, dismiss=dismiss))

    def _own[E: GtkEditor](self, editor: E) -> E:
        """Keep the form and open it over the window of this page."""
        root = self.box.get_root()
        if isinstance(root, Gtk.Window):
            getattr(editor.window, "set_transient_for")(root)
        self.dialogs.append(editor)
        return editor

    def show_error(self, message: str) -> None:
        show_error(self.error, message)

    def clear_error(self) -> None:
        self.error.set_text("")


class GtkSelectorView(SelectorView):
    """The household selector as a drop-down whose unavailable rows cannot be chosen."""

    def __init__(self):
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        padded(self.widget, 0)
        self.widget.add_css_class("household-shell")
        self.widget.set_vexpand(False)
        self.widget.set_valign(Gtk.Align.START)
        self.selector: Any = None
        self.command: Any = None
        self._shown: Hashable = None

    def _start(self) -> None:
        clear(self.widget)
        self.selector = self.command = None
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        separator.set_margin_top(8)
        separator.set_margin_bottom(8)
        self.widget.append(separator)
        self.error = feedback()
        self.widget.append(self.error)

    def show_command(self, caption: str, callback: Callable[[], None]) -> None:
        self._start()
        self.command = button(self.widget, caption, callback, "btn-primary")
        self.command.set_halign(Gtk.Align.FILL)

    def show_items(
        self, items: Sequence[SelectorItem], selected: Hashable, on_select: Callable[[Any], None],
    ) -> None:
        self._start()
        selector = self.selector = KeyDropDown()
        selector.add_css_class("workspace-selector")
        selector.add_css_class("feature-choice")
        selector.replace_choices([(item.key, item.caption) for item in items], selected)
        self._shown = selected
        factory = Gtk.SignalListItemFactory()
        factory.connect("bind", self._bind_list_item, items, ref(selector))
        selector.set_list_factory(factory)
        self.widget.append(selector)

        def changed(control, _property):
            if control is not self.selector:
                return
            position = control.get_selected()
            item = items[position] if position < len(items) else None
            if item is not None and item.selectable:
                on_select(item.key)
            elif item is None or item.key != self._shown:
                control.set_selected_key(self._shown)

        selector.connect("notify::selected", changed)

    @staticmethod
    def _bind_list_item(_factory, item, items, selector_ref):
        row = items[item.get_position()]
        item.set_selectable(row.selectable)
        item.set_activatable(row.selectable)
        if not row.caption:
            item.set_child(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            return
        caption = label(row.caption)
        selector = selector_ref()
        if selector is not None and item.get_position() == selector.get_selected():
            caption.add_css_class("bold-value")
        item.set_child(caption)

    def select(self, key: Hashable) -> None:
        self._shown = key
        self.selector.set_selected_key(key)

    def show_error(self, message: str) -> None:
        show_error(self.error, message)
