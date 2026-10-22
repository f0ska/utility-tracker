# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import AccountForm, TextField
from tests.parity.settings_form_cases import account_form
from ui.accounts import GtkAccounts
from ui.form_style import Adw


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


def children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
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

    def _present_in_shell(self, shell_width):
        page = self.accounts.widget
        parent = page.get_parent()
        if parent is self.window:
            self.window.set_child(None)
        elif parent is not None:
            parent.remove(page)
        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar = Gtk.Box()
        sidebar.set_size_request(200, -1)
        shell.append(sidebar)
        main = Gtk.Box()
        main.set_hexpand(True)
        main.append(page)
        shell.append(main)
        self.window.set_child(shell)
        self.window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        shell.allocate(shell_width, 700, -1, None)
        return main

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

    def test_each_adjustment_follows_its_own_field(self):
        from tests.gtk_form_style_conformance import settle
        for width in (350, 760):
            self.window.set_default_size(width, 700)
            settle()
            rows = entries(self.accounts.widget)
            controls = buttons(self.accounts.widget, 'Скоригувати баланс')
            for index, (row, control) in enumerate(zip(rows, controls)):
                _, field_rect = row.compute_bounds(self.accounts.widget)
                _, action_rect = control.compute_bounds(self.accounts.widget)
                self.assertGreaterEqual(action_rect.get_y(), field_rect.get_y() + field_rect.get_height())
                if index + 1 < len(rows):
                    _, next_rect = rows[index + 1].compute_bounds(self.accounts.widget)
                    self.assertLessEqual(action_rect.get_y() + action_rect.get_height(), next_rect.get_y())
                control.emit('clicked')
            self.assertEqual(['gas_supply', 'gas_distribution'], self.callbacks.adjustments[-2:])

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

    def test_account_form_keeps_inputs_and_actions_compact(self):
        """Settings controls must be bounded rather than spanning the whole screen."""
        self.assertTrue(all(
            entry.get_size_request()[0] <= 220
            for entry in entries(self.accounts.widget)
        ))
        self.assertTrue(all(
            button.get_halign() is Gtk.Align.END
            for button in buttons(self.accounts.widget, "Скоригувати баланс")
        ))
        save = buttons(self.accounts.widget, "Зберегти рахунки")[0]
        self.assertEqual(Gtk.Align.END, save.get_halign())

    def test_form_group_and_save_share_one_bounded_page(self):
        self.assertTrue(any(isinstance(w, Adw.PreferencesGroup) for w in descendants(self.accounts.widget)))
        self.assertEqual(760, self.accounts._page.clamp.get_maximum_size())
        self.assertIsNotNone(buttons(self.accounts.widget, "Зберегти рахунки")[0].get_parent())

    def test_desktop_form_uses_native_persistent_classic_entries(self):
        for entry in entries(self.accounts.widget):
            self.assertTrue(entry.get_parent().get_first_child().get_text())
            self.assertTrue(entry.get_hexpand())

    def test_desktop_shell_allocates_account_rows_and_actions_inside_main_pane(self):
        """At both supported desktop widths, no account control crosses the main edge."""
        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.accounts.widget.get_policy()[0])
                for control in (*entries(self.accounts.widget), *buttons(self.accounts.widget, "Скоригувати баланс")):
                    visible, bounds = control.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertGreaterEqual(bounds.get_x(), 0)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())


if __name__ == "__main__":
    unittest.main()
