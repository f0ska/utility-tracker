"""The view contract of shared screens built from GTK controls."""
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any
from weakref import ref

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from gtk_ui.controls import KeyDropDown, OverflowMenu, button, label
from gtk_ui.dialogs import ModalWindow
from gtk_ui.form_style import (
    FormFeedback,
    FormPage,
    action_button,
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
    COLLAPSE_FILTERS_CAPTION,
    EXPAND_FILTERS_CAPTION,
    RESET_FILTERS_CAPTION,
    AreaRhythm,
    CommandRole,
    Editor,
    Filter,
    FormArea,
    NoticeTone,
    Page,
    PageTabs,
    SelectorItem,
    SelectorView,
)

_SPACING = {"fields": 16, "groups": 24, "options": 8}


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class GtkFormArea:
    """Form content inside a native section."""

    def __init__(self, native: Any):
        self.native = native

    def add_text(self, text: str) -> Gtk.Label:
        caption = label(text)
        self.native.append(caption)
        return caption

    def add_heading(self, text: str) -> None:
        self.native.append(card_header(text))

    def add_notice(self, text: str = "", *, tone: NoticeTone = "warning") -> FormFeedback:
        notice = FormFeedback()
        notice.add_css_class("reminder-banner" if tone == "warning" else "form-error")
        notice.set_text(text)
        notice.set_visible(bool(text))
        notice.connect("notify::label", lambda widget, _property: widget.set_visible(bool(widget.get_text())))
        self.native.append(notice)
        return notice

    def add_command(self, caption: str, callback: Callable[[], None]) -> Any:
        area = actions()
        self.native.append(area)
        return button(area, caption, callback)

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self.native.append(details_table(
            headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        ))

    def add_section(self, title: str | None = None, *, rhythm: AreaRhythm = "fields") -> "GtkFormArea":
        nested = section(title, spacing=_SPACING[rhythm])
        self.native.append(nested)
        return GtkFormArea(nested)

    def set_visible(self, visible: bool) -> None:
        self.native.set_visible(visible)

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
        self.checks: dict[Hashable, Any] = {}
        self._by_user = True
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

    def add_section(self, title: str) -> GtkFormArea:
        native = self.page.add_section(title)
        self.page.body.reorder_child_after(self.actions, native)
        return GtkFormArea(native)

    def _section(self, area: FormArea | None) -> Any:
        if area is None:
            return self.box
        assert isinstance(area, GtkFormArea)
        return area.native

    def entry(
        self, key: Hashable, caption: str, initial: object = "", *,
        area: FormArea | None = None, read_only: bool = False, field_key: str | None = None,
        hint: str | None = None,
    ) -> Any:
        entry = entry_row(self._section(area), caption, initial, help_text=hint)
        entry.set_editable(not read_only)
        self.entries[key] = entry
        if field_key is not None:
            self._field_keys[field_key] = key
        return entry

    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None, empty: str | None = None, hint: str | None = None,
    ) -> Any:
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(
            self._section(area), caption, control, empty or f"Немає доступних варіантів: {caption.lower()}", hint,
        )
        self.choices[key] = control
        return control

    @contextmanager
    def _silently(self) -> Iterator[None]:
        previous, self._by_user = self._by_user, False
        try:
            yield
        finally:
            self._by_user = previous

    def set_text(self, key: Hashable, text: str) -> None:
        with self._silently():
            self.entries[key].set_text(text)

    def set_caption(self, key: Hashable, caption: str) -> None:
        control = self._control(key)
        control.get_parent().get_first_child().set_text(caption)
        control.update_property([Gtk.AccessibleProperty.LABEL], [caption])

    def on_enter(self, key: Hashable, callback: Callable[[], None]) -> None:
        self.entries[key].connect("activate", lambda _entry: callback())

    def replace_choices(self, key: Hashable, items: Iterable[tuple[Hashable, str]], selected: Hashable) -> None:
        with self._silently():
            self.choices[key].replace_choices(items, selected)

    def select(self, key: Hashable, selected: Hashable) -> None:
        with self._silently():
            self.choices[key].set_selected_key(selected)

    def check(self, key: Hashable, caption: str, checked: bool, *, area: FormArea | None = None) -> None:
        control = Gtk.CheckButton()
        control.set_active(checked)
        field_row(self._section(area), caption, control)
        self.checks[key] = control

    def option(self, key: Hashable, caption: str, checked: bool = False, *, area: FormArea | None = None) -> None:
        control = Gtk.CheckButton(label=caption, active=checked)
        text = control.get_last_child()
        if isinstance(text, Gtk.Label):
            text.set_wrap(True)
            text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._section(area).append(control)
        self.checks[key] = control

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

    def selected(self, key: Hashable) -> Any:
        return self.choices[key].get_selected_key()

    def checked(self, key: Hashable) -> bool:
        return self.checks[key].get_active()

    def value(self, key: Hashable) -> int:
        return self.numbers[key].get_value_as_int()

    def take(self, key: Hashable) -> Any:
        if key in self.choices:
            return self.choices.pop(key).get_selected_key()
        if key in self.checks:
            return self.checks.pop(key).get_active()
        return self.entries.pop(key).get_text()

    def set_enabled(self, key: Hashable, enabled: bool) -> None:
        self._control(key).set_sensitive(enabled)

    def _control(self, key: Hashable) -> Any:
        return next(fields[key] for fields in (self.entries, self.choices, self.checks, self.numbers) if key in fields)

    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        def changed(*_args: object) -> None:
            if self._by_user:
                callback()

        signal = next(signal for signal, fields in (
            ("changed", self.entries), ("notify::selected", self.choices),
            ("toggled", self.checks), ("value-changed", self.numbers),
        ) if key in fields)
        self._control(key).connect(signal, changed)

    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> Any:
        self.actions.set_visible(True)
        self.save = button(self.actions, caption, callback, f"btn-{role}")
        return self.save

    def show_error(self, message: str, *, focus: Hashable | None = None) -> None:
        show_error(self.error, message, focus=None if focus is None else self._control(focus))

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

    def __init__(self, page: "GtkPage", title: str | None, *, compact: bool = False, long_menu: bool = False):
        self._page = page
        self._long_menu = long_menu
        self.native = content_card()
        self._header = card_header(title or "")
        if title is not None:
            self.native.append(self._header)
            if not compact:
                self._space_header(6, 7)
        self._menu: OverflowMenu | None = None
        self._commands: Any = None

    def _space_header(self, above: int, below: int) -> None:
        """A title alone has the space of a section heading; a menu brings its own height."""
        title = self._header.get_first_child()
        title.set_margin_top(above)
        title.set_margin_bottom(below)

    def add_text(self, text: str, *, strong: bool = False) -> None:
        caption = label(text)
        if strong:
            caption.add_css_class("settings-section-title")
        self.native.append(caption)

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary", label: str | None = None,
    ) -> None:
        if self._commands is None:
            self._commands = actions()
            self._commands.set_margin_top(0)
            self.native.append(self._commands)
        command = self._page.controls[key] = button(
            self._commands, caption, lambda: self._page.invoke(callback), f"btn-{role}",
        )
        if label is not None:
            command.update_property([Gtk.AccessibleProperty.LABEL], [label])

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
        enabled: bool = True,
    ) -> None:
        self._page.controls[key] = self._open_menu().add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive, enabled=enabled,
        )

    def _open_menu(self) -> OverflowMenu:
        if self._menu is None:
            self._menu = OverflowMenu(card=True, scrollable=self._long_menu)
            self._header.append(self._menu)
            self._space_header(0, 0)
        return self._menu

    def add_menu_separator(self) -> None:
        self._open_menu().add_separator()

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        self.native.append(details_table(
            headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        ))


class GtkTable:
    """A table whose last column holds a command or the menu of each row."""

    def __init__(self, page: "GtkPage", headers: Sequence[str], rows: Iterable[Sequence[str]], **columns: Any):
        self._page = page
        self._column = len(headers) - 1
        self.native = details_table(headers, rows, **columns)
        self._menus: dict[int, OverflowMenu] = {}
        self.keys: list[Hashable] = []

    def _keep(self, key: Hashable, command: Any) -> None:
        self._page.controls[key] = command
        self.keys.append(key)

    def add_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, label: str,
    ) -> None:
        command = action_button(caption, "btn-secondary")
        command.set_valign(Gtk.Align.CENTER)
        command.get_child().set_wrap(True)
        command.update_property([Gtk.AccessibleProperty.LABEL], [label])
        command.connect("clicked", lambda _button: self._page.invoke(callback))
        self.native.attach(command, self._column, row + 1, 1, 1)
        self._keep(key, command)

    def add_menu_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        destructive: bool = False,
    ) -> None:
        if row not in self._menus:
            self._menus[row] = OverflowMenu()
            self.native.attach(self._menus[row], self._column, row + 1, 1, 1)
        self._keep(key, self._menus[row].add_action(
            caption, lambda: self._page.invoke(callback), destructive=destructive,
        ))


class GtkListing:
    def __init__(self, page: "GtkPage", title: str, *, expanded: bool, on_expanded: Callable[[bool], None]):
        self._page = page
        self.native = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.native.append(card_header(title))
        self._expander = Gtk.Expander()
        self._expander.set_expanded(expanded)
        self._expander.connect("notify::expanded", lambda expander, _property: on_expanded(expander.get_expanded()))
        self._filters = section()
        self._expander.set_child(self._filters)
        self.native.append(self._expander)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.native.append(self._content)
        self._table: GtkTable | None = None

    def add_filter(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable,
        on_change: Callable[[Any], None],
    ) -> None:
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(self._filters, caption, control)
        control.connect("notify::selected", lambda *_args: on_change(control.get_selected_key()))
        self._page.filters[key] = control

    def set_filters_caption(self, caption: str) -> None:
        self._expander.set_label(caption)

    def _replace(self, content: Any) -> None:
        clear(self._content)
        for key in self._table.keys if self._table is not None else ():
            del self._page.controls[key]
        self._table = None
        self._content.append(content)

    def show_text(self, text: str) -> None:
        self._replace(label(text))

    def show_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> GtkTable:
        table = GtkTable(
            self._page, headers, rows, numeric_columns=numeric_columns, expanding_columns=expanding_columns,
        )
        self._replace(table.native)
        self._table = table
        return table


class _CardPanel:
    def __init__(self, page: "GtkPage"):
        self._page = page
        self.native = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)

    def add_text(self, text: str) -> None:
        self.native.append(label(text))

    def add_card(self, title: str, *, compact: bool = False) -> GtkCard:
        card = GtkCard(self._page, title, compact=compact)
        self.native.append(card.native)
        return card


class GtkFilteredCards(_CardPanel):
    """Cards below a card of filters; its toggle and reset command are native."""

    def __init__(
        self, page: "GtkPage", title: str, filters: Sequence[Filter], on_change: Callable[[str, str], None],
    ):
        super().__init__(page)
        self.filters = content_card()
        header = Gtk.Box(spacing=16)
        self.filters.append(header)

        status = Gtk.Box(spacing=8, hexpand=True, valign=Gtk.Align.CENTER)
        header.append(status)
        heading = label(title)
        heading.add_css_class("card-title")
        self._count = label("")
        self._count.add_css_class("filter-count")
        self._summary = label("")
        self._summary.add_css_class("dim-label")
        self._summary.set_width_chars(1)
        for widget in (heading, self._count, self._summary):
            status.append(widget)

        self._fields = Gtk.Box(spacing=16, homogeneous=True, visible=False)
        self.filters.append(self._fields)
        controls = []
        for item in filters:
            column = section()
            self._fields.append(column)
            control = KeyDropDown()
            control.replace_choices(item.items, item.selected)
            choice_row(column, item.caption, control)
            controls.append((control, item.items[0][0]))
            page.filters[item.key] = control

        def reset():
            for control, everything in controls:
                control.set_selected_key(everything)

        commands = actions()
        commands.set_margin_top(0)
        commands.set_valign(Gtk.Align.CENTER)
        header.append(commands)
        self._reset = button(commands, RESET_FILTERS_CAPTION, reset)
        commands.append(self._create_toggle())
        for (control, _everything), item in zip(controls, filters):
            control.connect(
                "notify::selected", lambda choice, _property, key=item.key: on_change(key, choice.get_selected_key()),
            )

    def _create_toggle(self) -> Gtk.ToggleButton:
        toggle = Gtk.ToggleButton()
        toggle.add_css_class("btn-primary-soft")
        content = Gtk.Box(spacing=8)
        caption = Gtk.Label()
        chevron = Gtk.Image(pixel_size=16)
        content.append(caption)
        content.append(chevron)
        toggle.set_child(content)

        def update(*_args):
            expanded = toggle.get_active()
            self._fields.set_visible(expanded)
            text = COLLAPSE_FILTERS_CAPTION if expanded else EXPAND_FILTERS_CAPTION
            caption.set_text(text)
            chevron.set_from_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
            toggle.update_property([Gtk.AccessibleProperty.LABEL], [text])
            # GTK reads the expanded state from an integer GValue.
            toggle.update_state([Gtk.AccessibleState.EXPANDED], [int(expanded)])

        toggle.connect("toggled", update)
        update()
        return toggle

    def set_summary(self, count: str, summary: str, *, active: bool) -> None:
        self._count.set_text(count)
        self._summary.set_text(summary)
        self._reset.set_sensitive(active)

    def clear(self) -> None:
        clear(self.native)


class GtkPage(Page):
    """A page that scrolls by itself, or one embedded in a page that does."""

    def __init__(self, *, embedded: bool = False):
        self.box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 0 if embedded else 24)
        self.box.set_spacing(24)
        self.widget: Any = self.box
        if not embedded:
            self.widget = Gtk.ScrolledWindow()
            self.widget.set_child(self.box)
        self.dialogs: list[GtkEditor] = []
        self.controls: dict[Hashable, Any] = {}
        self.filters: dict[Hashable, Any] = {}
        self.tabs: Any = None

    def start(self, title: str, *, parent_title: str | None = None) -> None:
        clear(self.box)
        self.controls = {}
        self.filters = {}
        self.tabs = None
        self._menu: OverflowMenu | None = None
        self._commands = actions()
        heading = self._heading_box()
        heading.append(heading_row(label(title), self._commands, parent_title=parent_title))
        self.content = _OpenContent()
        heading.append(self.content)
        self.error = feedback()
        self.content.append(self.error)

    def _heading_box(self) -> Gtk.Box:
        """The box of the title and the texts about the page."""
        return self.box

    def add_text(self, text: str) -> None:
        self.content.append(label(text))

    def add_heading(self, text: str) -> None:
        self.box.append(card_header(text))

    def add_card(
        self, title: str | None = None, *, compact: bool = False, long_menu: bool = False,
    ) -> GtkCard:
        card = GtkCard(self, title, compact=compact, long_menu=long_menu)
        self.box.append(card.native)
        return card

    def add_progress(self, completed: int, total: int, caption: str) -> None:
        self.box.append(Gtk.ProgressBar(fraction=completed / total, show_text=True, text=caption))

    def add_step(
        self, key: Hashable, title: str, description: str, *, status: str, done: bool,
        caption: str, callback: Callable[[], Editor | None],
    ) -> None:
        card = content_card(spacing=8)
        self.box.append(card)
        badge = Gtk.Label(label=status)
        badge.add_css_class("status-badge-paid" if done else "status-badge-neutral")
        card.append(card_header(title, badge))
        card.append(label(description))
        self._add_commands(card, key, caption, callback, "secondary")

    def _add_commands(
        self, box: Gtk.Box, key: Hashable, caption: str, callback: Callable[[], Editor | None], role: CommandRole,
    ) -> None:
        area = actions()
        box.append(area)
        self.controls[key] = button(area, caption, lambda: self.invoke(callback), f"btn-{role}")

    def add_body_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = "secondary",
    ) -> None:
        self._add_commands(self.box, key, caption, callback, role)

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *, expanding_columns: Sequence[int] = (),
    ) -> GtkTable:
        table = GtkTable(self, headers, rows, expanding_columns=expanding_columns)
        self.box.append(table.native)
        return table

    def add_listing(self, title: str, *, expanded: bool, on_expanded: Callable[[bool], None]) -> GtkListing:
        listing = GtkListing(self, title, expanded=expanded, on_expanded=on_expanded)
        self.box.append(listing.native)
        return listing

    def add_filtered_cards(
        self, title: str, filters: Sequence[Filter], on_change: Callable[[str, str], None],
    ) -> GtkFilteredCards:
        cards = GtkFilteredCards(self, title, filters, on_change)
        self.box.append(cards.filters)
        self.box.append(cards.native)
        return cards

    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[_CardPanel, ...]:
        tabs = self.tabs = Gtk.Notebook()
        tabs.set_show_border(False)
        tabs.add_css_class("meter-notebook")
        self.box.append(tabs)
        panels = tuple(_CardPanel(self) for _title in titles)
        for title, panel in zip(titles, panels):
            panel.native.set_margin_top(24)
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
        role: CommandRole = "secondary", enabled: bool = True,
    ) -> None:
        command = self.controls[key] = button(
            self._commands, caption, lambda: self.invoke(callback), f"btn-{role}",
        )
        command.set_sensitive(enabled)

    def add_menu_command(self, key: Hashable, caption: str, callback: Callable[[], Editor | None]) -> None:
        if self._menu is None:
            self._menu = OverflowMenu()
            self._commands.append(self._menu)
        self.controls[key] = self._menu.add_action(caption, lambda: self.invoke(callback))

    def new_editor(
        self, title: str, on_success: Callable[[], None], *, dismiss: str | None = CLOSE_CAPTION,
        over: Editor | None = None,
    ) -> GtkEditor:
        assert over is None or isinstance(over, GtkEditor)
        root = self.box.get_root() if over is None else over.window
        editor = GtkEditor(title, on_success, root if isinstance(root, Gtk.Window) else None, dismiss=dismiss)
        self.dialogs.append(editor)
        return editor

    def show_error(self, message: str) -> None:
        show_error(self.error, message)

    def clear_error(self) -> None:
        self.error.set_text("")


class _TabbedPage(GtkPage):
    """A page behind a tab: its text follows the heading closely and it always opens at its top."""

    def __init__(self):
        super().__init__()
        self.widget.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.widget.set_vexpand(True)

    def start(self, title: str, *, parent_title: str | None = None) -> None:
        super().start(title, parent_title=parent_title)
        self.widget.get_vadjustment().set_value(0)

    def _heading_box(self) -> Gtk.Box:
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.box.append(heading)
        return heading


class GtkPageTabs(PageTabs):
    def __init__(self):
        self.widget = Gtk.Notebook(scrollable=True)
        self.widget.add_css_class("catalogue-notebook")
        self._pages: dict[str, GtkPage] = {}

    @property
    def pages(self) -> Mapping[str, GtkPage]:
        return self._pages

    def add_page(self, key: str, title: str) -> GtkPage:
        page = self._pages[key] = _TabbedPage()
        self.widget.append_page(page.widget, Gtk.Label(label=title))
        return page

    def show(self, key: str) -> None:
        self.widget.set_current_page(list(self._pages).index(key))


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
