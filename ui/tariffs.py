# pyright: reportMissingImports=false

from typing import Protocol

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import SubmitTariffs, TariffForm


class TariffReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def tariff_form(self) -> TariffForm: ...


class TariffCallbacks(Protocol):
    def submit_tariff_form(self, command: SubmitTariffs) -> None: ...


class GtkTariffs:
    """GTK adapter for the tariff settings form."""

    def __init__(
        self,
        workflows: TariffReader,
        callbacks: TariffCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._entries = {}
        self._form = None

        self._root = Gtk.ScrolledWindow()
        self._root.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self._box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=15,
        )
        self._box.add_css_class("dashboard-container")
        self._root.set_child(self._box)

    @property
    def widget(self):
        return self._root

    def refresh(self):
        form = self._workflows.tariff_form()
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Tariff form contains duplicate field keys")

        self._clear_container(self._box)
        self._form = form
        self._entries = {}

        title = Gtk.Label(label="Налаштування тарифів")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self._box.append(title)

        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(15)
        self._box.append(grid)

        for index, field in enumerate(form.fields):
            label_text = field.label
            if field.unit:
                label_text += f" ({field.unit})"
            label = Gtk.Label(label=f"{label_text}:")
            label.set_halign(Gtk.Align.START)
            grid.attach(label, 0, index, 1, 1)

            entry = Gtk.Entry()
            entry.set_text(
                "" if field.initial is None else str(field.initial)
            )
            entry.set_sensitive(field.editable)
            if field.lock_reason:
                entry.set_tooltip_text(field.lock_reason)
            grid.attach(entry, 1, index, 1, 1)
            self._entries[field.key] = entry

        save = Gtk.Button(label="Зберегти тарифи")
        save.add_css_class("btn-primary")
        save.connect("clicked", self._submit)
        self._box.append(save)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        return bool(entry.grab_focus())

    def _submit(self, _button):
        if self._form is None:
            raise RuntimeError("Tariff form has not been loaded")
        command = self._form.submission({
            key: entry.get_text()
            for key, entry in self._entries.items()
        })
        self._callbacks.submit_tariff_form(command)

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
