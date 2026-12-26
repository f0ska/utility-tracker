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


def catalogue_card(root, title):
    header = next(w for w in descendants(root) if w.has_css_class('card-header')
                  and w.get_first_child().get_text() == title)
    return header.get_parent()


def catalogue_menu_items(root, caption):
    for menu in descendants(root):
        if not isinstance(menu, Gtk.MenuButton) or not menu.has_css_class('catalogue-overflow'):
            continue
        for button in descendants(menu.get_popover()):
            if isinstance(button, Gtk.Button) and button.get_label() == caption:
                yield menu, button


def catalogue_inline_buttons(root, caption):
    return [w for w in descendants(root) if isinstance(w, Gtk.Button)
            and w.get_label() == caption and w.get_ancestor(Gtk.Popover) is None]


def catalogue_control(root, caption, *, open_popup=False):
    inline = next(iter(catalogue_inline_buttons(root, caption)), None)
    if inline is not None:
        return inline
    menu, button = next(catalogue_menu_items(root, caption))
    if open_popup:
        menu.popup()
    return button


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
        return catalogue_control(root, caption)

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
        sidebar = app.sidebar['catalogue'].get_parent()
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
        selector = app.household_selector.view.selector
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
        return '\n'.join(w.get_text() for w in descendants(widget)
                         if isinstance(w, Gtk.Label) and w.get_ancestor(Gtk.Popover) is None)

    def find_button(self, widget, caption):
        root = widget.get_root()
        if isinstance(root, Gtk.Window):
            widget = root
        return next(w for w in descendants(widget) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def command(self, editor, caption):
        return self.find_button(editor.window, caption)

    def open(self, page, key):
        if isinstance(key, tuple) and key not in page.controls:
            # The command of a service is on its page, which opens from the service list.
            if (key[0], 'open') not in page.controls:
                self.click(page.controls['back'])
            self.click(page.controls[key[0], 'open'])
        self.click(page.controls[key])
        return page.dialogs[-1]

    def submit(self, editor, **values):
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.click(editor.save)
        self.assertEqual('', self.rendered(editor.error))
