# pyright: reportMissingImports=false

from typing import Protocol, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import AccountForm, SubmitAccounts


class AccountReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def account_form(self) -> AccountForm: ...


class AccountCallbacks(Protocol):
    def submit_account_form(self, command: SubmitAccounts) -> None: ...

    def open_balance_adjustment(self, account_key: str) -> None: ...


class GtkAccounts:
    """GTK adapter for account numbers and balance-adjustment triggers."""

    def __init__(
        self,
        workflows: AccountReader,
        callbacks: AccountCallbacks,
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
        from application.desktop_interfaces import DesktopWorkflows
        from ui.households import GtkHouseholdAccounts, household_mode
        if household_mode(self._workflows):
            if not hasattr(self, 'household'):
                self.household = GtkHouseholdAccounts(cast(DesktopWorkflows, self._workflows), self.refresh)
            self._clear_container(self._box)
            if self.household.widget.get_parent() is not None:
                self.household.widget.unparent()
            self._box.append(self.household.widget)
            self.household.refresh()
            return
        form = self._workflows.account_form()
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Account form contains duplicate field keys")
        if any(not field.account_key.strip() for field in form.fields):
            raise ValueError("Account form contains an empty account key")

        self._clear_container(self._box)
        self._form = form
        self._entries = {}

        title = Gtk.Label(label="Особові рахунки")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self._box.append(title)

        section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
        )
        section.add_css_class("settings-section")
        section.set_size_request(760, -1)
        section.set_halign(Gtk.Align.START)

        grid = Gtk.Grid()
        grid.set_row_spacing(12)
        grid.set_column_spacing(18)
        grid.set_halign(Gtk.Align.START)
        section.append(grid)

        for index, field in enumerate(form.fields):
            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=16,
            )
            row.set_hexpand(True)

            label = Gtk.Label(
                label=f"{field.label} (Особовий рахунок):"
            )
            label.set_halign(Gtk.Align.START)
            label.set_size_request(280, -1)
            row.append(label)

            entry = Gtk.Entry()
            entry.set_text(field.initial)
            entry.set_hexpand(True)
            row.append(entry)
            self._entries[field.key] = entry

            adjustment = Gtk.Button(label="Скоригувати баланс")
            adjustment.add_css_class("btn-secondary")
            adjustment.set_halign(Gtk.Align.START)
            adjustment.connect(
                "clicked",
                lambda _button, account_key=field.account_key:
                    self._callbacks.open_balance_adjustment(account_key),
            )
            row.append(adjustment)
            grid.attach(row, 0, index, 1, 1)

        save = Gtk.Button(label="Зберегти рахунки")
        save.add_css_class("btn-primary")
        save.set_halign(Gtk.Align.START)
        save.connect("clicked", self._submit)
        section.append(save)
        self._box.append(section)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        return bool(entry.grab_focus())

    def _submit(self, _button):
        if self._form is None:
            raise RuntimeError("Account form has not been loaded")
        command = self._form.submission({
            key: entry.get_text()
            for key, entry in self._entries.items()
        })
        self._callbacks.submit_account_form(command)

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
