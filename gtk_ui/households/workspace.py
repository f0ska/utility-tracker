"""Workspace selection."""
# pyright: reportMissingImports=false
from collections.abc import Callable
from weakref import ref

from gi.repository import Gtk

from application.desktop.interfaces import DesktopWorkflows
from core.households import (
    HouseholdError,
)
from gtk_ui.controls import KeyDropDown, button, label
from gtk_ui.form_style import (
    choice,
    feedback,
    show_error,
)

from .page import HouseholdPage, clear


class GtkHouseholdShell(HouseholdPage):
    MANAGEMENT = object()
    _SEPARATOR = object()
    _PROMPT = object()

    def __init__(
        self, workflows: DesktopWorkflows, on_success: Callable[[], None],
        *, open_management: Callable[[], None] | None = None,
        open_create: Callable[[], None] | None = None,
    ):
        super().__init__(workflows, on_success, scrollable=False)
        self.open_management = open_management
        self.open_create = open_create
        self.box.add_css_class('household-shell')
        self.box.set_vexpand(False)
        self.box.set_valign(Gtk.Align.START)

    def refresh(self, *, managing=False, on_management_page=False):
        clear(self.box)
        self.controls = {}
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        separator.set_margin_top(8)
        separator.set_margin_bottom(8)
        self.box.append(separator)
        self.error = feedback()
        self.box.append(self.error)
        if not self.workflows.list_household_management():
            self.selector = None
            if self.open_create is not None:
                add = button(self.box, 'Додати оселю', self.open_create, 'btn-primary')
                add.set_halign(Gtk.Align.FILL)
                self.controls['new'] = add
            return

        self.selector = KeyDropDown()
        self.selector.add_css_class('workspace-selector')
        context = self.workflows.context
        items: list[tuple[object, str]] = [(h.household_id, h.name) for h in self.workflows.list_households()]
        if items:
            items.append((self._SEPARATOR, ''))
        items.append((self.MANAGEMENT, 'Керування оселями'))
        show_prompt = managing and not on_management_page
        if show_prompt:
            items.insert(0, (self._PROMPT, 'Оберіть оселю'))
        selected = context.household_id if context else None
        if managing:
            selected = self._PROMPT if show_prompt else self.MANAGEMENT
        self.selector.replace_choices(items, selected)
        if selected is None:
            self.selector.set_selected(Gtk.INVALID_LIST_POSITION)
        self._selected = self.selector.get_selected_key()
        factory = Gtk.SignalListItemFactory()
        factory.connect('bind', self._bind_list_item, show_prompt, ref(self.selector))
        self.selector.set_list_factory(factory)
        self.box.append(choice(self.selector, 'Немає осель'))
        self.selector.connect('notify::selected', self.select)

    @staticmethod
    def _bind_list_item(_factory, item, show_prompt, selector_ref):
        caption = item.get_item().get_string()
        actionable = bool(caption) and not (show_prompt and item.get_position() == 0)
        item.set_selectable(actionable)
        item.set_activatable(actionable)
        if caption:
            caption_label = label(caption)
            selector = selector_ref()
            if selector is not None and item.get_position() == selector.get_selected():
                caption_label.add_css_class('bold-value')
            item.set_child(caption_label)
        else:
            item.set_child(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

    def select(self, selector, _property):
        if selector is not self.selector:
            return
        selected = selector.get_selected_key()
        if selected == self._selected:
            return
        if selected in (self._SEPARATOR, self._PROMPT, None):
            if self._selected is None:
                selector.set_selected(Gtk.INVALID_LIST_POSITION)
            else:
                selector.set_selected_key(self._selected)
            return
        try:
            if selected is self.MANAGEMENT:
                if self.open_management is not None:
                    self.open_management()
                return
            self.workflows.select_household(selected)
        except HouseholdError as error:
            if self._selected is None:
                selector.set_selected(Gtk.INVALID_LIST_POSITION)
            else:
                selector.set_selected_key(self._selected)
            show_error(self.error, str(error))
            return
        self.on_success()


def add_household_editor(editor, submit):
    editor.entry('name', 'Назва оселі')
    editor.entry('address', 'Адреса (необов’язково)')
    editor.action('Додати оселю', lambda: submit(editor.text('name'), editor.text('address')))
    return editor
