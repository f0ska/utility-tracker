# pyright: reportMissingImports=false

from typing import Protocol, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import AccountForm, SubmitAccounts
from ui.form_style import FormPage, actions, entry_row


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

        self._page = FormPage('Особові рахунки')
        self._page.widget.set_child(None)
        self._box.append(self._page.clamp)

        for field in form.fields:
            section = self._page.add_section()
            entry = entry_row(section, f"{field.label} (Особовий рахунок):", field.initial)
            self._entries[field.key] = entry

            adjustment = Gtk.Button(label="Скоригувати баланс")
            adjustment.add_css_class("btn-secondary")
            adjustment.add_css_class("form-native-action")
            adjustment.set_halign(Gtk.Align.END)
            adjustment.connect(
                "clicked",
                lambda _button, account_key=field.account_key:
                    self._callbacks.open_balance_adjustment(account_key),
            )
            footer = actions()
            footer.append(adjustment)
            section.add(footer)

        save = Gtk.Button(label="Зберегти рахунки")
        save.add_css_class("btn-primary")
        save.add_css_class("form-native-action")
        save.add_css_class("suggested-action")
        save.set_halign(Gtk.Align.START)
        save.connect("clicked", self._submit)
        save.set_halign(Gtk.Align.END)
        self._page.add_actions().append(save)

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
