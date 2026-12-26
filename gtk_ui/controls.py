"""Reusable GTK controls."""
# pyright: reportMissingImports=false

from gi.repository import Gtk, Pango

from gtk_ui.form_style import (
    action,
)


def label(text):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_wrap(True)
    widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return widget


def button(box, text, callback, style='btn-secondary'):
    return action(box, text, callback, style)


class OverflowMenu(Gtk.MenuButton):
    """Commands anchored to their record or page heading."""

    def __init__(self, *, card=False, scrollable=False):
        self.items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        contents = self.items
        if scrollable:
            contents = Gtk.ScrolledWindow(
                child=Gtk.Viewport(child=self.items, scroll_to_focus=True),
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                width_request=240, max_content_height=240, propagate_natural_height=True,
            )
        self.popover = Gtk.Popover(child=contents, halign=Gtk.Align.END)
        super().__init__(child=Gtk.Label(label='⋮'), popover=self.popover, valign=Gtk.Align.CENTER)
        self.add_css_class('catalogue-overflow')
        caption = 'Дії картки' if card else 'Дії сторінки'
        self.set_tooltip_text(caption)
        self.update_property([Gtk.AccessibleProperty.LABEL], [caption])

    def add_action(self, caption, callback, *, enabled=True, destructive=False):
        def activate():
            self.popover.popdown()
            callback()

        button = action(self.items, caption, activate, 'btn-danger' if destructive else 'flat')
        button.set_halign(Gtk.Align.FILL)
        button.set_sensitive(enabled)
        title = button.get_child()
        title.set_xalign(0)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_max_width_chars(32)
        title.set_width_chars(1)
        return button

    def add_separator(self):
        self.items.append(Gtk.Separator())


class KeyDropDown(Gtk.DropDown):
    """Native caption selection with stable, opaque application keys."""

    def __init__(self):
        super().__init__()
        # The open list keeps the native rows; only the selected caption gives way.
        self.set_list_factory(self.get_factory())
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._set_up_selected)
        factory.connect('bind', self._bind_selected)
        self.set_factory(factory)
        self._keys = []
        self._model = Gtk.StringList.new([])
        self.set_model(self._model)

    @staticmethod
    def _set_up_selected(_factory, item):
        # Both ends stay visible: the end of a path tells two databases apart.
        item.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE))

    @staticmethod
    def _bind_selected(_factory, item):
        item.get_child().set_label(item.get_item().get_string())

    def get_selected_key(self):
        position = self.get_selected()
        return self._keys[position] if 0 <= position < len(self._keys) else None

    def set_selected_key(self, key):
        try:
            position = self._keys.index(key)
        except ValueError:
            return False
        self.set_selected(position)
        return True

    def replace_choices(self, items, selected=None):
        previous = self.get_selected_key() if selected is None else selected
        items = list(items)
        self._keys = [key for key, _caption in items]
        self._model.splice(0, self._model.get_n_items(), [caption for _key, caption in items])
        if not self.set_selected_key(previous):
            self.set_selected(0 if items else Gtk.INVALID_LIST_POSITION)


def create_string_dropdown(items, selected=0):
    model = Gtk.StringList.new(items)
    factory = Gtk.SignalListItemFactory()

    def setup(factory, list_item):
        label = Gtk.Label()
        label.set_xalign(0)
        label.set_margin_start(8)
        label.set_margin_end(8)
        label.set_margin_top(6)
        label.set_margin_bottom(6)
        list_item.set_child(label)

    def bind(factory, list_item):
        item = list_item.get_item()
        label = list_item.get_child()
        label.set_text(item.get_string() if item else "")

    factory.connect("setup", setup)
    factory.connect("bind", bind)

    dropdown = Gtk.DropDown(model=model, factory=factory)
    dropdown.add_css_class("compact-dropdown")
    dropdown.set_selected(selected)
    return dropdown
