"""Own GTK shell routes, workspace selection transitions and refresh order."""
import logging
from dataclasses import replace

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib

from app_logging import APP_LOGGER_NAME, get_log_path, get_log_status, mark_logs_seen
from application import DesktopWorkflowError
from application.desktop.contract import ActionKey, ConflictError
from gtk_ui.actions import (
    GtkShellActions,
    show_acknowledgement,
    show_household_creation,
)
from gtk_ui.dashboard import getting_started_guide
from gtk_ui.dashboard_actions import apply_dashboard_action
from gtk_ui.households.page import has_selected_household
from gtk_ui.households.terminal import terminal_editor
from gtk_ui.refresh import apply_refreshes
from gtk_ui.shell_effects import GtkShellEffects

LOGGER = logging.getLogger(APP_LOGGER_NAME)


class GtkShellNavigation:
    def _initialize_shell_navigation(self):
        self.effects = GtkShellEffects(
            self.show_success_dialog,
            self.show_error_dialog,
        )
        self._managing_households = False
        self._has_active_households = False
        self.active_tab = "dashboard"
        self.details_period = None
        self.details_origin = "dashboard"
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
        self._style_sidebar(self.stack.get_visible_child_name())
        self._refresh_household_selector()
        self.refresh_dashboard()
        self.refresh_log_banner()
        GLib.timeout_add_seconds(3, self.refresh_log_banner)

    def _apply_refreshes(self, targets):
        apply_refreshes(self, targets)

    def _household_changed(self):
        self.refresh_dashboard()
        if self._workspace_actions_allowed():
            self.refresh_history()

    def _provider_cutoff_changed(self):
        if self._workspace_actions_allowed():
            self.services.refresh()
            self.refresh_meters()
        self._household_changed()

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

    def _refresh_household_selector(self):
        self._has_active_households = bool(self.workflows.list_households())
        self._update_workspace_actions()
        self.household_shell.refresh(
            managing=self._managing_households,
            on_management_page=self.active_tab == "household-management",
        )

    def _open_household_creation(self):
        if self._managing_households:
            self.switch_tab("household-management")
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

    def _workspace_actions_allowed(self):
        return not self._managing_households and has_selected_household(self.workflows)

    def _update_workspace_actions(self):
        self.btn_dash.set_sensitive(not self._managing_households or not self._has_active_households)
        enabled = self._workspace_actions_allowed()
        for control in (self.btn_hist, self.btn_meters, self.btn_readings):
            control.set_sensitive(enabled)
        self.btn_services.set_sensitive(enabled and self._has_active_households)

    def _workspace_changed(self):
        self._managing_households = False
        self.details_period = None
        self._refresh_household_selector()
        if self._workspace_actions_allowed():
            self.refresh_history()
            self.refresh_meters()
        self.services.show_list()
        self.accounts.context = None
        self.accounts.refresh()
        self.switch_tab("dashboard")

    def refresh_log_banner(self):
        if not hasattr(self, "log_banner"):
            return True

        status = get_log_status()
        unseen_count = status["unseen_count"]
        self.log_banner.set_visible(unseen_count > 0)

        if unseen_count > 0:
            errors = status["error_count"]
            log_type = "помилки" if errors else "попередження"
            self.log_banner_label.set_text(
                f"Є нові {log_type} в журналі: {unseen_count}. Останній запис: {status['last_message']}"
            )

        return True

    def on_open_log_clicked(self, btn):
        log_path = get_log_path()
        try:
            Gio.AppInfo.launch_default_for_uri(
                GLib.filename_to_uri(log_path, None),
                None,
            )
        except Exception:
            self.show_info_dialog("Журнал", f"Файл журналу:\n{log_path}")

    def on_hide_log_banner_clicked(self, btn):
        mark_logs_seen()
        self.refresh_log_banner()

    def _style_sidebar(self, active_route):
        buttons = {
            "dashboard": self.btn_dash,
            "getting-started": self.btn_guide,
            "history": self.btn_hist,
            "meters": self.btn_meters,
            "services": self.btn_services,
            "catalogue": self.btn_catalogue,
            "settings": self.btn_settings,
        }
        for button in buttons.values():
            button.remove_css_class("sidebar-button-active")
        if active_route == "service-account":
            active_route = "services"
        if active_route in buttons:
            buttons[active_route].add_css_class("sidebar-button-active")

    def switch_tab(self, tab_name, *, preserve_history=False):
        if tab_name == "service-account":
            return
        if tab_name == "dashboard" and not self.btn_dash.get_sensitive():
            return
        if tab_name not in ("household-management", "dashboard", "getting-started", "catalogue", "settings") and not self._workspace_actions_allowed():
            return
        if tab_name == "services" and not self.btn_services.get_sensitive():
            return
        if tab_name == "household-management" and not self._managing_households:
            self.workflows.enter_household_management()
            self._managing_households = True
            self.services.service_id = None
            self.services.show_accounts = False
            self.accounts.context = None
            self.details_period = None
            self._update_workspace_actions()
        if tab_name == "services":
            self.services.service_id = None
            self.services.show_accounts = False
        self.active_tab = tab_name
        self.stack.set_visible_child_name(tab_name)

        self._style_sidebar(tab_name)
        if tab_name == "settings":
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "catalogue":
            self.catalogue.refresh()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "household-management":
            self.household_management.refresh()
            self._refresh_household_selector()
        elif tab_name == "services":
            self.services.refresh()
        elif tab_name == "meters":
            self.refresh_meters()
        elif tab_name == "getting-started":
            self.refresh_dashboard()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "dashboard":
            self.refresh_dashboard()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "history":
            if preserve_history:
                self.refresh_history()
            else:
                from application.desktop.contract import HistoryFilter
                self.history.refresh(HistoryFilter())

    def refresh_dashboard(self):
        active = self._has_active_households
        allowed = active and self._workspace_actions_allowed()
        help_open = self.active_tab == "getting-started"
        screen = self.workflows.dashboard() if allowed else None
        self.dashboard_warning.set_label("Оберіть оселю, щоб продовжити.")
        self.dashboard_warning.set_visible(active and not allowed)
        self.dashboard.widget.set_visible(allowed or not active)
        if screen is not None and screen.has_saved_charge:
            self.dashboard.refresh(screen)
            if not help_open:
                return
        if not help_open and active and not allowed:
            return
        progress = self.workflows.getting_started(screen) if screen is not None else None
        context = self.workflows.context

        def guide():
            return getting_started_guide(
                progress, lambda target: self._navigate_guide(context, target, progress),
                has_active_households=active,
            )

        if not active or (screen is not None and not screen.has_saved_charge):
            self.dashboard.show_guide(guide(), screen)
        if help_open:
            self.guide.show_guide(guide())

    def _navigate_guide(self, context, target, progress):
        try:
            self.workflows.validate_context(context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        if target == "household":
            if self.workflows.list_households():
                self.switch_tab("household-management")
            else:
                self._open_household_creation()
        elif self._workspace_actions_allowed():
            categories = {
                "providers": "providers" if progress.providers else "services",
                "catalogue": "services",
                "tariffs": "tariffs",
            }
            if target in categories:
                self.switch_tab("catalogue")
                self.catalogue.show_category(categories[target])
            elif target == "period":
                self.show_readings_entry_dialog()
            else:
                self.switch_tab(target)

    def copy_amount(self, amount):
        self.effects.copy(f"{amount:.2f}")

    def open_quick_report(self, period):
        self.show_report_modal(period)

    def _validate_retained_context(self, context):
        try:
            if not self._workspace_actions_allowed():
                raise ConflictError("Оберіть оселю, щоб продовжити")
            self.workflows.validate_context(context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return False
        return True

    def open_retained_dashboard_details(self, period, context):
        if self._validate_retained_context(context):
            self.open_dashboard_details(period)

    def open_provider_followup(self, context, notice, *, switch):
        if not self._validate_retained_context(context):
            return
        try:
            self.services.open_provider_followup(context, notice, switch=switch)
        except ValueError as error:
            self.show_error_dialog("Помилка", str(error))

    def open_retained_history_details(self, period, context):
        if self._validate_retained_context(context):
            self.open_history_details(period)

    def open_retained_quick_report(self, period, context):
        if self._validate_retained_context(context):
            self.open_quick_report(period)

    def open_retained_history_export(self, context):
        if self._validate_retained_context(context):
            self.open_history_export()

    def copy_retained_amount(self, amount, context):
        if not self._validate_retained_context(context):
            return False
        try:
            self.copy_amount(amount)
        except Exception:
            self.show_error_dialog("Помилка", "Не вдалося скопіювати суму")
            return False
        return True

    def open_dashboard_details(self, period):
        self.show_details_view(period, origin="dashboard")

    def perform_retained_dashboard_action(self, command):
        try:
            if not self._workspace_actions_allowed():
                raise ConflictError("Оберіть оселю, щоб продовжити")
            if command.context != self.workflows.context:
                raise ConflictError("Робочий простір змінився; відкрийте форму знову")
            if command.action in (ActionKey.SKIP, ActionKey.CANCEL_SKIP):
                result = self.workflows.execute_action(command)
                self._apply_refreshes(result.refresh)
                return
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        apply_dashboard_action(self, command.action, command.period, command.service_key)

    def perform_dashboard_action(self, key, period, service_key):
        if self._workspace_actions_allowed():
            apply_dashboard_action(self, key, period, service_key)

    def refresh_history(self):
        if self._workspace_actions_allowed():
            self.history.refresh()

    def open_history_details(self, period):
        self.show_details_view(period, origin="history")

    def open_history_export(self):
        self.on_export_clicked(None)

    def refresh_tariffs(self):
        self.catalogue.refresh()

    def on_register_readings_clicked(self, btn):
        self.show_readings_entry_dialog(None)

    def on_edit_reading_clicked(self, period):
        self.show_readings_entry_dialog(period)

    def show_info_dialog(self, title, msg):
        show_acknowledgement(title, msg, "info", self.win)

    def show_success_dialog(self, title, msg):
        show_acknowledgement(title, msg, "success", self.win)

    def show_error_dialog(self, title, msg, transient_for=None):
        LOGGER.error("%s: %s", title, msg)
        self.refresh_log_banner()
        show_acknowledgement(title, f"❌ {msg}", "danger", transient_for or self.win)

    def refresh_meters(self):
        if self._workspace_actions_allowed():
            self.meters.refresh()
        self._refresh_household_selector()

    def open_service_account(self, context, account_id, parent_title):
        if self._workspace_actions_allowed():
            self.accounts.show(context, account_id, parent_title=parent_title)
            self.active_tab = "service-account"
            self.stack.set_visible_child_name(self.active_tab)
            self._style_sidebar(self.active_tab)

    def close_service_account(self):
        if self._workspace_actions_allowed() and self.accounts.context == self.workflows.context:
            self.active_tab = "services"
            self.stack.set_visible_child_name(self.active_tab)
            self._style_sidebar(self.active_tab)
            self.services.refresh()

    def refresh_accounts(self):
        if self._workspace_actions_allowed():
            self.accounts.refresh()
            self.services.refresh()

    def show_details_view(self, period, origin="dashboard"):
        if not self._workspace_actions_allowed():
            return
        try:
            screen = self.workflows.details(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            self.switch_tab(origin)
            return

        parent = "Історія" if origin == "history" else "Панель"
        self.details.show(replace(screen, back_label="← Назад"), parent_title=parent)
        self.details_period = screen.period
        self.details_origin = origin
        self.active_tab = "details"
        self.stack.set_visible_child_name("details")
        self._style_sidebar("history")

    def close_details(self):
        self.switch_tab(self.details_origin, preserve_history=True)

    def show_readings_entry_dialog(self, period=None, *, require_editable=False):
        if self._workspace_actions_allowed():
            self._actions.show_readings_entry_dialog(period, require_editable=require_editable)

    def on_enter_billed_clicked(self, period, service):
        self._actions.on_enter_billed_clicked(period, service)

    def on_pay_clicked(self, period, service):
        self._actions.on_pay_clicked(period, service)

    def on_skip_clicked(self, period, service):
        self._actions.on_skip_clicked(period, service)

    def on_cancel_skip_clicked(self, period, service):
        self._actions.on_cancel_skip_clicked(period, service)

    def on_cancel_payment_clicked(self, period, service):
        self._actions.on_cancel_payment_clicked(period, service)

    def show_report_modal(self, period):
        if self._workspace_actions_allowed():
            self._actions.show_report_modal(period)

    def on_export_clicked(self, btn):
        if self._workspace_actions_allowed():
            self._actions.export()
