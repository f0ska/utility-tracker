"""Render the shared main window state with GTK pages, dialogs and effects."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib

import app_logging
from gtk_ui.actions import GtkEntryForms, show_acknowledgement
from gtk_ui.dashboard import getting_started_guide
from gtk_ui.shell_effects import GtkShellEffects
from presentation.navigation import (
    CATALOGUE,
    HISTORY,
    LOG_BANNER_REFRESH_SECONDS,
    MANAGEMENT,
    METERS,
    SERVICE_ACCOUNT,
    SERVICES,
    ShellNavigation,
)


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

    def refresh_page(self, route, *, restart=False):
        if route == HISTORY:
            self.history.refresh(restart=restart)
        elif route == SERVICES and restart:
            self.services.show_list()
        else:
            if route == SERVICE_ACCOUNT and restart:
                self.accounts.context = None
            {
                METERS: self.meters,
                SERVICES: self.services,
                SERVICE_ACCOUNT: self.accounts,
                CATALOGUE: self.catalogue,
                MANAGEMENT: self.household_management,
            }[route].refresh()

    def forget_household_pages(self):
        self.services.service_id = None
        self.services.show_accounts = False
        self.accounts.context = None

    def show_dashboard_prompt(self, message):
        self.dashboard_warning.set_label(message or "")
        self.dashboard_warning.set_visible(message is not None)
        self.dashboard.widget.set_visible(message is None)

    def show_dashboard(self, screen):
        self.dashboard.refresh(screen)

    def _guide(self, state):
        return getting_started_guide(
            state.progress, lambda target: self._navigate_guide(state, target),
            has_active_households=state.has_active_households,
        )

    def show_dashboard_guide(self, guide, screen):
        self.dashboard.show_guide(self._guide(guide), screen)

    def show_guide(self, guide):
        self.guide.show_guide(self._guide(guide))

    def show_catalogue_category(self, category):
        self.catalogue.show_category(category)

    def show_details(self, screen, *, parent_title):
        self.details.show(screen, parent_title=parent_title)

    def open_service_account(self, context, account_id, parent_title):
        if self._workspace_actions_allowed():
            self.accounts.show(context, account_id, parent_title=parent_title)
            self._show_route(SERVICE_ACCOUNT)

    def close_service_account(self):
        if self._workspace_actions_allowed() and self.accounts.context == self.workflows.context:
            self._show_route(SERVICES)
            self.refresh_page(SERVICES)

    def open_provider_followup(self, context, notice, *, switch):
        if not self._validate_retained_context(context):
            return
        try:
            self.services.open_provider_followup(context, notice, switch=switch)
        except ValueError as error:
            self.show_error_dialog("Помилка", str(error))

    # Effects

    def copy_text(self, text):
        self.effects.copy(text)

    def show_log_banner(self, message):
        if self.log_banner is None:
            return
        self.log_banner.set_visible(message is not None)
        if message is not None:
            self.log_banner_label.set_text(message)

    def open_file(self, path):
        Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(path, None), None)

    def show_acknowledgement(self, title, message, role, parent=None):
        show_acknowledgement(title, message, role, parent or self.win)
