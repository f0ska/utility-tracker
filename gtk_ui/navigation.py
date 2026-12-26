"""Render the shared main window state with GTK pages, dialogs and effects."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib

import app_logging
from gtk_ui.actions import GtkEntryForms, show_acknowledgement
from gtk_ui.shell_effects import GtkShellEffects
from presentation.navigation import LOG_BANNER_REFRESH_SECONDS, ShellNavigation


class GtkShellNavigation(ShellNavigation):
    application_log = app_logging

    def _initialize_shell_navigation(self):
        super()._initialize_shell_navigation()
        # Startup failures are reported before the shell with its banner is built.
        self.log_banner = None
        self.effects = GtkShellEffects(
            self.show_success_dialog,
            self.show_error_dialog,
        )
        self.entry_forms = GtkEntryForms(
            parent=lambda: self.win,
            effects=lambda: self.effects,
            **self._entry_form_effects(),
        )

    def _start_shell_navigation(self):
        super()._start_shell_navigation()
        GLib.timeout_add_seconds(LOG_BANNER_REFRESH_SECONDS, self.refresh_log_banner)

    # Pages

    def show_page(self, route):
        self.stack.set_visible_child_name(route)

    def apply_sidebar_state(self):
        for route, button in self.sidebar.items():
            button.set_sensitive(self.route_enabled(route))
            if route == self.active_sidebar_route:
                button.add_css_class("sidebar-button-active")
            else:
                button.remove_css_class("sidebar-button-active")
        self.btn_readings.set_sensitive(self.readings_enabled)

    def refresh_history_page(self, *, restart):
        self.history.refresh(restart=restart)

    def show_dashboard_prompt(self, message):
        self.dashboard_warning.set_label(message or "")
        self.dashboard_warning.set_visible(message is not None)
        self.dashboard.widget.set_visible(message is None)

    def show_dashboard(self, screen):
        self.dashboard.refresh(screen)

    def show_dashboard_guide(self, screen):
        return self.dashboard.show_guide(screen)

    def show_details(self, screen, *, parent_title):
        self.details.show(screen, parent_title=parent_title)

    # Effects

    def copy_text(self, text):
        self.effects.copy(text)

    def show_log_banner(self, message):
        if self.log_banner is None:
            return
        self.log_banner.set_visible(message is not None)
        if message is not None:
            self.log_banner_label.set_text(message)

    def show_update_strip(self, message, commands):
        """No GTK build is packaged, so none has an offer; the settings show the state."""

    def block_input(self, blocked):
        """Only a build that installs updates blocks its window."""

    def open_file(self, path):
        Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(path, None), None)

    def show_acknowledgement(self, title, message, role, parent=None):
        show_acknowledgement(title, message, role, parent or self.win)
