# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import AccountForm, TextField
from ui.accounts import GtkAccounts


class StubAccountWorkflow:
    def __init__(self, form):
        self.form = form

    def account_form(self):
        return self.form


class RecordingAccountCallbacks:
    def __init__(self):
        self.commands = []
        self.adjustments = []

    def submit_account_form(self, command):
        self.commands.append(command)

    def open_balance_adjustment(self, account_key):
        self.adjustments.append(account_key)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def entries(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Entry)
    ]


def buttons(widget, label):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
        and child.get_label() == label
    ]


def account_form():
    return AccountForm((
        TextField(
            "account.gas_supply",
            "Газ (Споживання)",
            "SUPPLY-123",
            "gas_supply",
        ),
        TextField(
            "account.gas_distribution",
            "Газ (Розподіл)",
            "DIST-456",
            "gas_distribution",
        ),
    ))


class GtkAccountsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = StubAccountWorkflow(account_form())
        self.callbacks = RecordingAccountCallbacks()
        self.accounts = GtkAccounts(self.workflow, self.callbacks)
        self.accounts.refresh()
        self.window = Gtk.Window()
        self.window.set_child(self.accounts.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def test_form_renders_account_labels_values_and_styles(self):
        text = {label.get_text() for label in labels(self.accounts.widget)}
        self.assertTrue({
            "Особові рахунки",
            "Газ (Споживання) (Особовий рахунок):",
            "Газ (Розподіл) (Особовий рахунок):",
        }.issubset(text))
        self.assertEqual(
            ["SUPPLY-123", "DIST-456"],
            [entry.get_text() for entry in entries(self.accounts.widget)],
        )
        self.assertTrue(
            buttons(self.accounts.widget, "Зберегти рахунки")[0]
            .has_css_class("btn-primary")
        )
        self.assertTrue(all(
            button.has_css_class("btn-secondary")
            for button in buttons(
                self.accounts.widget,
                "Скоригувати баланс",
            )
        ))

    def test_save_and_adjustment_callbacks_keep_exact_payloads(self):
        form_entries = entries(self.accounts.widget)
        form_entries[0].set_text(" NEW-SUPPLY ")
        form_entries[1].set_text("NEW-DIST")

        adjustment_buttons = buttons(
            self.accounts.widget,
            "Скоригувати баланс",
        )
        adjustment_buttons[0].emit("clicked")
        adjustment_buttons[1].emit("clicked")
        buttons(self.accounts.widget, "Зберегти рахунки")[0].emit("clicked")

        self.assertEqual(
            ["gas_supply", "gas_distribution"],
            self.callbacks.adjustments,
        )
        self.assertEqual(1, len(self.callbacks.commands))
        command = self.callbacks.commands[0]
        self.assertEqual({
            "account.gas_supply": " NEW-SUPPLY ",
            "account.gas_distribution": "NEW-DIST",
        }, dict(command.values))
        self.assertEqual({
            "account.gas_supply": "SUPPLY-123",
            "account.gas_distribution": "DIST-456",
        }, dict(command.baseline))

    def test_validation_focus_maps_to_the_real_entry(self):
        self.assertTrue(
            self.accounts.focus_field("account.gas_distribution")
        )
        while GLib.MainContext.default().iteration(False):
            pass
        focused = self.window.get_focus()
        self.assertTrue(
            focused.is_ancestor(entries(self.accounts.widget)[1])
        )
        self.assertFalse(self.accounts.focus_field("unknown"))

    def test_invalid_refresh_keeps_the_previous_form_intact(self):
        form = account_form()
        self.workflow.form = AccountForm((
            form.fields[0],
            form.fields[0],
        ))

        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            self.accounts.refresh()

        self.workflow.form = AccountForm((
            TextField(
                "account.invalid",
                "Некоректний",
                "",
                " ",
            ),
        ))
        with self.assertRaisesRegex(ValueError, "empty account key"):
            self.accounts.refresh()

        text = {label.get_text() for label in labels(self.accounts.widget)}
        self.assertIn(
            "Газ (Розподіл) (Особовий рахунок):",
            text,
        )


if __name__ == "__main__":
    unittest.main()
