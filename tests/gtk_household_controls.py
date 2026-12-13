"""Common controls for native GTK household scenarios."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from typing import Any
from unittest import TestCase
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


class GtkHouseholdControls(TestCase):
    pages: list[Any]

    @classmethod
    def setUpClass(cls):
        Gtk.init()

    @staticmethod
    def drain():
        while GLib.MainContext.default().iteration(False):
            pass

    @staticmethod
    def catalogue_button(root, caption):
        return next(w for w in descendants(root) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def open_catalogue_editor(self, catalogue, root, caption):
        editors = []
        create_editor = catalogue._editor

        def capture(*args):
            editor = create_editor(*args)
            editors.append(editor)
            return editor

        with patch.object(catalogue, '_editor', side_effect=capture):
            self.click(self.catalogue_button(root, caption))
        editor, = editors
        self.addCleanup(editor.window.destroy)
        return editor

    def assert_single_catalogue_route(self, app):
        sidebar = app.btn_catalogue.get_parent()
        titles = [widget.get_text() for widget in descendants(sidebar) if isinstance(widget, Gtk.Label)]
        self.assertEqual(1, titles.count('Послуги й тарифи'))
        self.assertNotIn('Тарифи', titles)
        self.assertNotIn('Постачальники', titles)
        self.assertIsNone(app.stack.get_child_by_name('tariffs'))
        self.assertIsNone(app.stack.get_child_by_name('providers'))

    @staticmethod
    def workspace(workflows):
        context = workflows.context
        assert context is not None
        return context

    @staticmethod
    def shell_selector(app):
        selector = app.household_shell.selector
        assert selector is not None
        return selector

    def close_pages(self):
        for page in self.pages:
            for editor in page.dialogs:
                editor.window.destroy()
        self.drain()

    def click(self, control):
        self.assertTrue(control.get_sensitive())
        control.emit('clicked')
        self.drain()
        for page in self.pages:
            for owner in [page] + page.dialogs:
                if owner.error.get_text():
                    self.assertTrue(owner.error.get_visible())
                    self.assertTrue(owner.error.get_wrap())
                    self.assertTrue(owner.error.has_css_class('form-error'))

    def choose(self, control, key):
        self.assertTrue(control.set_selected_key(key))
        self.drain()

    def fill(self, entry, value):
        entry.set_text(value)

    def rendered(self, widget):
        if isinstance(widget, Gtk.Label):
            return widget.get_text()
        return '\n'.join(w.get_text() for w in descendants(widget) if isinstance(w, Gtk.Label))

    def find_button(self, widget, caption):
        root = widget.get_root()
        if isinstance(root, Gtk.Window):
            widget = root
        return next(w for w in descendants(widget) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def open(self, page, key):
        self.click(page.controls[key])
        return page.dialogs[-1]

    def submit(self, editor, **values):
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.click(editor.save)
        self.assertEqual('', self.rendered(editor.error))
