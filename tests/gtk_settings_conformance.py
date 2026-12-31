"""Settings, backups, Google Drive and recovery in real GTK windows."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from contextlib import contextmanager
from time import monotonic, sleep
from unittest.mock import patch

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gtk

from composition.gtk_application import UtilityTrackerApp
from gtk_ui.views import GtkPageForm
from tests.gtk_household_controls import GtkHouseholdControls, descendants
from tests.parity.settings_cases import SettingsCases


class GtkSettingsTests(SettingsCases, GtkHouseholdControls):
    number = 0

    def setUp(self):
        super().setUp()
        self.pages = []
        self.enterContext(patch.object(UtilityTrackerApp, "install_system_icon"))
        self.enterContext(patch("gtk_ui.views.open_in_browser", return_value=True))

    def show(self, launch):
        app = UtilityTrackerApp(launch)
        GtkSettingsTests.number += 1
        app.set_application_id(f"{app.get_application_id()}.SettingsTest{GtkSettingsTests.number}")
        app.register(None)
        app.activate()

        def close():
            for window in app.get_windows():
                window.destroy()
            app.do_shutdown()
            self.drain()

        self.addCleanup(close)
        self.drain()
        return app

    def catalogue(self, app):
        return app.catalogue

    def switch_to_settings(self, app):
        self.click(app.sidebar["settings"])

    def wait(self, condition):
        deadline = monotonic() + 10
        while not condition():
            self.assertLess(monotonic(), deadline, "Timed out")
            self.drain()
            sleep(0.005)
        self.drain()

    @contextmanager
    def chosen_file(self, path):
        def choose(_form, _title, chosen, _failed, *, save_as=None):
            if path is not None:
                chosen(path)

        with patch.object(GtkPageForm, "choose_file", choose):
            yield

    @contextmanager
    def browser(self, *, opens):
        addresses = []

        def opened(*arguments):
            addresses.extend(argument for argument in arguments if isinstance(argument, str))
            return opens

        with patch("gtk_ui.views.open_in_browser", opened):
            yield addresses

    def confirmation(self, title):
        return next((window for window in getattr(Gtk.Window, "list_toplevels")()
                     if window.get_visible() and window.get_title() == title), None)

    def window(self, app):
        return app.win

    def window_text(self, app):
        return self.rendered(app.win)

    def sidebar_text(self, app):
        return "\n".join(self.rendered(button) for button in app.sidebar.values())

    def theme_is_dark(self):
        return Adw.StyleManager.get_for_display(Gdk.Display.get_default()).get_dark()

    def rendered(self, widget):
        if isinstance(widget, Gtk.Label):
            return widget.get_text()
        return "\n".join(label.get_text() for label in descendants(widget)
                         if isinstance(label, Gtk.Label) and label.get_child_visible())

    def commands(self, widget):
        return {button.get_label() for button in descendants(widget)
                if isinstance(button, Gtk.Button) and button.get_visible()}

    def toggle(self, check):
        check.set_active(not check.get_active())
        self.drain()

    def focused(self, control):
        focus = control.get_root().get_focus()
        return focus is control or (focus is not None and focus.is_ancestor(control))

    def control_enabled(self, control):
        return control.is_sensitive()


del GtkHouseholdControls
