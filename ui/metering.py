"""GTK controls for the shared metering capability."""
# pyright: reportMissingImports=false

from gi.repository import Gtk

from ui.form_style import (
    action,
)


def label(text):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_wrap(True)
    return widget


def button(box, text, callback, style='btn-secondary'):
    return action(box, text, callback, style)


class KeyDropDown(Gtk.DropDown):
    """Native caption selection with stable, opaque application keys."""

    def __init__(self):
        super().__init__()
        self._keys = []
        self._model = Gtk.StringList.new([])
        self.set_model(self._model)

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
