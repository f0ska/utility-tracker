"""Render the shared main window state with GTK pages, dialogs and effects."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib

import app_logging
from application.desktop.contract import HistoryFilter
from gtk_ui.actions import (
    GtkShellActions,
    show_acknowledgement,
    show_household_creation,
)
from gtk_ui.dashboard import getting_started_guide
from gtk_ui.households.terminal import terminal_editor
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
        self._actions = GtkShellActions(
            parent=lambda: self.win,
            workflows=lambda: self.workflows,
            effects=lambda: self.effects,
            refresh=lambda targets: self._apply_refreshes(targets),
            validate_context=lambda context: self._validate_retained_context(context),
            show_success=lambda title, message: self.show_success_dialog(title, message),
            show_error=lambda *args, **kwargs: self.show_error_dialog(*args, **kwargs),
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

    def show_household_selector(self, *, managing, on_management_page):
        self.household_shell.refresh(managing=managing, on_management_page=on_management_page)

    def refresh_page(self, route, *, restart=False):
        if route == HISTORY:
            if restart:
                self.history.refresh(HistoryFilter())
            else:
                self.history.refresh()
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

    # Household screens and forms

    def _open_archive_final_period(self, pending):
        context = self.workflows.select_household(pending.household_id)
        self._workspace_changed()
        self._open_meter_final_period(
            context, pending, lambda: self.workflows.validate_archive_final_reading(context, pending),
        )

    def _open_meter_final_period(self, context, pending, revalidate):
        editor = terminal_editor(self.meters, context, pending.service_id, pending=pending, revalidate=revalidate)
        editor.on_success = self._provider_cutoff_changed
        editor.window.present()

    def _open_household_creation(self):
        if self._managing_households:
            self.switch_tab(MANAGEMENT)
        context = self.workflows.context

        def create(name, address):
            household = self.workflows.create_household(context, name, address.strip() or None)
            if not self._managing_households:
                self.workflows.select_household(household.household_id)

        def created():
            if self._managing_households:
                self.household_management.changed()
            else:
                self._workspace_changed()

        show_household_creation(self.win, create, created, self.household_management.dialogs)

    def open_provider_followup(self, context, notice, *, switch):
        if not self._validate_retained_context(context):
            return
        try:
            self.services.open_provider_followup(context, notice, switch=switch)
        except ValueError as error:
            self.show_error_dialog("Помилка", str(error))

    def show_readings_entry_dialog(self, period=None, *, require_editable=False):
        if self._workspace_actions_allowed():
            self._actions.show_readings_entry_dialog(period, require_editable=require_editable)

    def open_quick_report(self, period):
        if self._workspace_actions_allowed():
            self._actions.show_report_modal(period)

    def open_history_export(self):
        if self._workspace_actions_allowed():
            self._actions.export()

    def open_billed_form(self, period, service_key):
        self._actions.on_enter_billed_clicked(period, service_key)

    def open_payment_form(self, period, service_key):
        self._actions.on_pay_clicked(period, service_key)

    def open_payment_cancellation(self, period, service_key):
        self._actions.on_cancel_payment_clicked(period, service_key)

    def skip_payment(self, period, service_key):
        self._actions.on_skip_clicked(period, service_key)

    def cancel_skip(self, period, service_key):
        self._actions.on_cancel_skip_clicked(period, service_key)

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
