import logging
import os
import sys

from app_logging import (
    APP_LOGGER_NAME,
    get_log_path,
    get_log_status,
    mark_logs_seen,
    setup_logging,
)
from paths import APP_ID, icon_source_path, linux_icon_dir, project_path

setup_logging()
LOGGER = logging.getLogger(APP_LOGGER_NAME)


import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from application import (
    DesktopApplication,
    DesktopWorkflowError,
    RecalculationRequest,
    ValidationError,
    build_desktop_application,
)
from application.composition import kyiv_clock
from application.desktop_contract import ActionKey, ConflictError, PeriodFormMode
from application.gtk_startup import GtkStartupCoordinator, run_gtk_application
from application.onboarding import OnboardingError
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from paths import database_path
from ui.accounts import GtkAccounts
from ui.billing_forms import GtkBilledForm, GtkPaymentForm
from ui.dashboard import GtkDashboard
from ui.dashboard_actions import apply_dashboard_action
from ui.details import GtkDetails
from ui.dialogs import ModalWindow
from ui.form_style import FormPage, action, actions
from ui.history import GtkHistory
from ui.households import (
    GtkHouseholdManagement,
    GtkHouseholdServices,
    GtkHouseholdShell,
    GtkProviders,
    HouseholdEditor,
    add_household_editor,
    household_mode,
)
from ui.ledger_forms import (
    GtkBalanceAdjustmentCancellationForm,
    GtkBalanceAdjustmentForm,
    GtkPaymentCancellationForm,
)
from ui.metering import GtkMetering
from ui.period_form import GtkPeriodForm
from ui.refresh import apply_refreshes
from ui.reporting_forms import GtkExportForm, GtkQuickReport
from ui.service_catalogue import GtkCatalogue
from ui.shell_effects import GtkShellEffects
from ui.sidebar_icons import sidebar_image
from ui.styles import install_application_styles
from ui.tariffs import GtkTariffs


class UtilityTrackerApp(Gtk.Application):
    def __init__(self, desktop=None, database=None, writer_lock=None, standalone=False):
        super().__init__(application_id=APP_ID,
                         flags=(Gio.ApplicationFlags.NON_UNIQUE if standalone
                                else Gio.ApplicationFlags.FLAGS_NONE))
        self._database = database
        self._writer_lock = writer_lock
        self._startup = None if desktop is not None else GtkStartupCoordinator(
            database, self._build_desktop,
            before_build=self._promote_writer_lock,
            household_setup=True,
        )
        self._defer_onboarding = self._startup is not None and self._startup.needs_onboarding
        desktop = None if self._defer_onboarding else (desktop or self._startup.desktop())
        self._catalogue_only = not self._defer_onboarding and GtkStartupCoordinator.catalogue_origin(database)
        if desktop is not None and not isinstance(desktop, DesktopApplication):
            raise TypeError("desktop must be a DesktopApplication")
        self.workflows = desktop.workflows if desktop is not None else None
        self.effects = GtkShellEffects(
            self.show_info_dialog,
            self.show_error_dialog,
        )
        self.install_system_icon()
        self._managing_households = False
        self._has_active_households = False
        self.active_tab = "dashboard"
        self.details_period = None
        self.details_origin = "dashboard"

    def install_system_icon(self):
        if sys.platform != "linux":
            return

        try:
            import shutil
            dest_dir = linux_icon_dir()
            os.makedirs(dest_dir, exist_ok=True)
            
            src_path = icon_source_path()
            if os.path.exists(src_path):
                shutil.copy2(src_path, os.path.join(dest_dir, f"{APP_ID}.svg"))
                shutil.copy2(src_path, os.path.join(dest_dir, "icon.svg"))
        except Exception:
            LOGGER.warning("Could not install system icon", exc_info=True)

    def do_activate(self):
        self.win = Gtk.ApplicationWindow(application=self)
        self.win.set_title("UtilityTracker")
        self.win.set_default_size(1200, 800)
        self.win.set_size_request(1024, 700)
        
        # Configure Window Icon for Taskbar/Dock
        try:
            icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
            icon_theme.add_search_path(project_path())
            icon_theme.add_search_path(linux_icon_dir())

            for icon_name in (APP_ID, "icon"):
                if icon_theme.has_icon(icon_name):
                    self.win.set_icon_name(icon_name)
                    break
            else:
                self.win.set_icon_name(APP_ID)
        except Exception:
            LOGGER.warning("Could not set window icon", exc_info=True)
        
        # Load CSS
        install_application_styles(Gdk.Display.get_default())

        if self._defer_onboarding:
            self._open_catalogue_database()
        else:
            self.build_ui()
        self.win.present()

    def _open_catalogue_database(self):
        try:
            desktop = self._startup.initialize_catalogue()
        except (OnboardingError, DatabaseWriterLockError) as error:
            page = FormPage("Початкове налаштування")
            page.body.append(Gtk.Label(label=str(error), wrap=True, xalign=0))
            action(page.add_actions(), "Спробувати ще раз", self._open_catalogue_database, "btn-primary")
            self.win.set_child(page.widget)
            return
        self.workflows = desktop.workflows
        self._defer_onboarding = False
        self._catalogue_only = True
        self.build_ui()

    def _build_desktop(self, *, database, clock=kyiv_clock):
        """Build ordinary GTK workflows after startup coordination."""
        return build_desktop_application(database=database, clock=clock)

    def _promote_writer_lock(self):
        """Add inode locking after publication before desktop composition opens it."""
        if self._writer_lock is not None:
            self._writer_lock.promote()

    # ==========================================
    # SHARED HELPERS
    # ==========================================
    @staticmethod
    def _clear_container(box):
        """Removes all children from a GTK Box container."""
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child

    def _apply_refreshes(self, targets, tariff_refresh=None):
        apply_refreshes(self, targets)
        if tariff_refresh is not None:
            self.tariffs.refresh_editor(
                tariff_refresh.account_key, tariff_refresh.effective_date,
            )

    def build_ui(self):
        # Main layout: Sidebar + Content Stack
        main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.win.set_child(main_box)
        
        # Sidebar
        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        sidebar_box.add_css_class("sidebar")
        sidebar_box.set_size_request(224, -1)
        main_box.append(sidebar_box)
        
        # Brand Title inside the sidebar
        title_label = Gtk.Label(label="UtilityTracker")
        title_label.add_css_class("title")
        title_label.set_margin_top(16)
        title_label.set_margin_bottom(16)
        title_label.set_halign(Gtk.Align.CENTER)
        sidebar_box.append(title_label)
        
        # Helper to create sidebar button with symbolic icon
        def create_sidebar_btn(route, text_label):
            btn = Gtk.Button()
            btn.add_css_class("sidebar-button")
            
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_halign(Gtk.Align.START)
            
            img = sidebar_image(route)
            box.append(img)
            
            lbl = Gtk.Label(label=text_label)
            box.append(lbl)
            
            btn.set_child(box)
            return btn
        
        # Sidebar Navigation Buttons
        self.btn_dash = create_sidebar_btn("dashboard", "Панель")
        self.btn_dash.add_css_class("sidebar-button-active")
        self.btn_dash.connect("clicked", lambda x: self.switch_tab("dashboard"))
        sidebar_box.append(self.btn_dash)
        
        self.btn_hist = create_sidebar_btn("history", "Історія")
        self.btn_hist.connect("clicked", lambda x: self.switch_tab("history"))
        sidebar_box.append(self.btn_hist)
        
        self.btn_tariffs = create_sidebar_btn("tariffs", "Тарифи")
        self.btn_tariffs.connect("clicked", lambda x: self.switch_tab("tariffs"))
        sidebar_box.append(self.btn_tariffs)
        self.btn_tariffs.set_visible(not self._catalogue_only)
        
        self.btn_accs = create_sidebar_btn("accounts", "Рахунки")
        self.btn_accs.connect("clicked", lambda x: self.switch_tab("accounts"))
        self.btn_meters = create_sidebar_btn("meters", "Лічильники")
        self.btn_meters.connect("clicked", lambda _button: self.switch_tab("meters"))
        sidebar_box.append(self.btn_accs)
        sidebar_box.append(self.btn_meters)
        
        self.btn_services = create_sidebar_btn("services", "Послуги оселі")
        self.btn_services.connect("clicked", lambda _button: self.switch_tab("services"))
        sidebar_box.append(self.btn_services)
        self.btn_providers = create_sidebar_btn("accounts", "Постачальники")
        self.btn_providers.connect("clicked", lambda _button: self.switch_tab("providers"))
        sidebar_box.append(self.btn_providers)
        self.btn_providers.set_visible(not self._catalogue_only)
        self.btn_catalogue = create_sidebar_btn("tariffs", "Послуги й тарифи")
        self.btn_catalogue.connect("clicked", lambda _button: self.switch_tab("catalogue"))
        sidebar_box.append(self.btn_catalogue)
        self.household_shell = GtkHouseholdShell(
            self.workflows, self._workspace_changed,
            open_management=lambda: self.switch_tab("household-management"),
            open_create=self._open_household_creation,
            allow_legacy=not self._catalogue_only,
        )
        sidebar_box.append(self.household_shell.widget)

        # Spacer to push action button to the bottom (like LocalSend)
        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        sidebar_box.append(spacer)
        
        # Action button at the bottom of the sidebar
        btn_add = self.btn_readings = Gtk.Button()
        btn_add.add_css_class("btn-primary")
        btn_add.set_margin_bottom(16)
        btn_add.set_margin_start(8)
        btn_add.set_margin_end(8)
        btn_add.connect("clicked", self.on_register_readings_clicked)
        
        box_add = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box_add.set_halign(Gtk.Align.CENTER)
        img_add = Gtk.Image.new_from_icon_name("list-add-symbolic")
        img_add.set_pixel_size(16)
        box_add.append(img_add)
        lbl_add = Gtk.Label(label="Показники")
        box_add.append(lbl_add)
        btn_add.set_child(box_add)
        
        sidebar_box.append(btn_add)
        
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content_box.set_hexpand(True)
        content_box.set_vexpand(True)
        main_box.append(content_box)

        self.log_banner = self.create_log_banner()
        content_box.append(self.log_banner)

        # Content Stack
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_transition_duration(250)
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        content_box.append(self.stack)
        
        # Build views
        self.build_dashboard_view()
        self.build_history_view()
        self.build_tariffs_view()
        self.build_accounts_view()
        self.meters = GtkMetering(self.workflows, lambda result: self._apply_refreshes(result.refresh),
                                  allow_presets=not self._catalogue_only,
                                  open_final_period=self._open_meter_final_period)
        self.stack.add_named(self.meters.widget, "meters")
        self.build_details_view()
        self.services = GtkHouseholdServices(self.workflows, self._household_changed,
                                             allow_presets=not self._catalogue_only)
        self.stack.add_named(self.services.widget, "services")
        self.providers = GtkProviders(self.workflows, self._household_changed)
        self.stack.add_named(self.providers.widget, "providers")
        self.catalogue = GtkCatalogue(
            self.workflows, today=lambda: kyiv_clock().date(), on_cutoff_changed=self._provider_cutoff_changed,
        )
        self.stack.add_named(self.catalogue.widget, "catalogue")
        self.household_management = GtkHouseholdManagement(
            self.workflows, self._refresh_household_selector, open_final_period=self._open_archive_final_period,
        )
        self.stack.add_named(self.household_management.widget, "household-management")
        
        # Initial refresh
        self._refresh_household_selector()
        self.refresh_dashboard()
        self.refresh_log_banner()
        GLib.timeout_add_seconds(3, self.refresh_log_banner)

    def _household_changed(self):
        if self._managing_households:
            return
        self.refresh_dashboard()
        self.refresh_history()

    def _provider_cutoff_changed(self):
        if self._workspace_actions_allowed() and household_mode(self.workflows):
            self.services.refresh()
            self.refresh_meters()
        self._household_changed()

    def _open_archive_final_period(self, household_id, period):
        self.workflows.select_household(household_id)
        self._workspace_changed()
        self._open_meter_final_period(period)

    def _open_meter_final_period(self, period):
        self.show_readings_entry_dialog(period, require_editable=True)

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

        editor = add_household_editor(HouseholdEditor("Нова оселя", created, self.win), create)
        self.household_management.dialogs.append(editor)
        editor.window.present()

    def _workspace_actions_allowed(self):
        return not self._managing_households and (
            not self._catalogue_only or (self._has_active_households and household_mode(self.workflows))
        )

    def _update_workspace_actions(self):
        self.btn_dash.set_sensitive(not self._managing_households or not self._has_active_households)
        enabled = self._workspace_actions_allowed()
        for control in (self.btn_hist, self.btn_tariffs, self.btn_accs, self.btn_meters, self.btn_readings):
            control.set_sensitive(enabled)
        self.btn_services.set_sensitive(enabled and self._has_active_households)

    def _workspace_changed(self):
        self._managing_households = False
        self.details_period = None
        self.refresh_history()
        self.refresh_accounts()
        self.refresh_tariffs()
        self.stack.remove(self.meters.widget)
        self.meters = GtkMetering(self.workflows, lambda result: self._apply_refreshes(result.refresh),
                                  allow_presets=not self._catalogue_only,
                                  open_final_period=self._open_meter_final_period)
        self.stack.add_named(self.meters.widget, "meters")
        self.refresh_meters()
        self.services.refresh()
        self.switch_tab("dashboard")

    def create_log_banner(self):
        banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        banner.add_css_class("log-banner")
        banner.set_margin_start(16)
        banner.set_margin_end(16)
        banner.set_margin_top(8)
        banner.set_visible(False)

        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(16)
        icon.set_valign(Gtk.Align.CENTER)
        banner.append(icon)

        self.log_banner_label = Gtk.Label()
        self.log_banner_label.set_hexpand(True)
        self.log_banner_label.set_halign(Gtk.Align.START)
        self.log_banner_label.set_valign(Gtk.Align.CENTER)
        self.log_banner_label.set_single_line_mode(True)
        self.log_banner_label.set_lines(1)
        self.log_banner_label.set_ellipsize(Pango.EllipsizeMode.END)
        banner.append(self.log_banner_label)

        btn_open = Gtk.Button(label="Відкрити лог")
        btn_open.add_css_class("btn-secondary")
        btn_open.set_valign(Gtk.Align.CENTER)
        btn_open.connect("clicked", self.on_open_log_clicked)
        banner.append(btn_open)

        btn_hide = Gtk.Button(label="Сховати")
        btn_hide.add_css_class("btn-secondary")
        btn_hide.set_valign(Gtk.Align.CENTER)
        btn_hide.connect("clicked", self.on_hide_log_banner_clicked)
        banner.append(btn_hide)

        return banner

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

    def switch_tab(self, tab_name, *, preserve_history=False):
        if self._catalogue_only and tab_name in ("tariffs", "providers"):
            return
        if tab_name == "dashboard" and not self.btn_dash.get_sensitive():
            return
        if tab_name not in ("household-management", "providers", "dashboard", "catalogue") and not self._workspace_actions_allowed():
            return
        if tab_name == "services" and not self.btn_services.get_sensitive():
            return
        if tab_name == "household-management" and not self._managing_households:
            self.workflows.enter_household_management()
            self._managing_households = True
            self.details_period = None
            self._update_workspace_actions()
        self.active_tab = tab_name
        self.stack.set_visible_child_name(tab_name)
        
        # Update sidebar styling
        self.btn_dash.remove_css_class("sidebar-button-active")
        self.btn_hist.remove_css_class("sidebar-button-active")
        self.btn_tariffs.remove_css_class("sidebar-button-active")
        self.btn_accs.remove_css_class("sidebar-button-active")
        self.btn_meters.remove_css_class("sidebar-button-active")
        
        self.btn_services.remove_css_class("sidebar-button-active")
        self.btn_providers.remove_css_class("sidebar-button-active")
        self.btn_catalogue.remove_css_class("sidebar-button-active")
        if tab_name == "providers":
            self.btn_providers.add_css_class("sidebar-button-active")
            self.providers.refresh()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "catalogue":
            self.btn_catalogue.add_css_class("sidebar-button-active")
            self.catalogue.refresh()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "household-management":
            self.household_management.refresh()
            self._refresh_household_selector()
        elif tab_name == "services":
            self.btn_services.add_css_class("sidebar-button-active")
            self.services.refresh()
        elif tab_name == "meters":
            self.btn_meters.add_css_class("sidebar-button-active")
            self.refresh_meters()
        elif tab_name == "dashboard":
            self.btn_dash.add_css_class("sidebar-button-active")
            self.refresh_dashboard()
            if self._managing_households:
                self._refresh_household_selector()
        elif tab_name == "history":
            self.btn_hist.add_css_class("sidebar-button-active")
            if preserve_history:
                self.refresh_history()
            else:
                from application.desktop_contract import HistoryFilter
                self.history.refresh(HistoryFilter())
        elif tab_name == "tariffs":
            self.btn_tariffs.add_css_class("sidebar-button-active")
            self.refresh_tariffs()
        elif tab_name == "accounts":
            self.btn_accs.add_css_class("sidebar-button-active")
            self.refresh_accounts()

    # ==========================================
    # DASHBOARD VIEW
    # ==========================================
    def build_dashboard_view(self):
        self.dashboard = GtkDashboard(self.workflows, self)
        dashboard_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.dashboard_warning = Gtk.Label(
            label="Осель не знайдено. Додайте оселю, щоб почати.",
            wrap=True,
            xalign=0,
        )
        self.dashboard_warning.add_css_class("reminder-banner")
        self.dashboard_warning.set_margin_top(24)
        self.dashboard_warning.set_margin_start(24)
        self.dashboard_warning.set_margin_end(24)
        dashboard_page.append(self.dashboard_warning)
        dashboard_page.append(self.dashboard.widget)
        self.dashboard.widget.set_vexpand(True)
        self.stack.add_named(dashboard_page, "dashboard")

    def refresh_dashboard(self):
        show_accounting = self._workspace_actions_allowed()
        self.dashboard_warning.set_label(
            "Оберіть оселю, щоб продовжити." if self._has_active_households
            else "Осель не знайдено. Додайте оселю, щоб почати."
        )
        self.dashboard_warning.set_visible(not self._has_active_households or not show_accounting)
        self.dashboard.widget.set_visible(show_accounting)
        if show_accounting:
            self.dashboard.refresh()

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

    # ==========================================
    # HISTORY VIEW
    # ==========================================
    def build_history_view(self):
        self.history = GtkHistory(self.workflows, self)
        self.stack.add_named(self.history.widget, "history")

    def refresh_history(self):
        self.history.refresh()

    def open_history_details(self, period):
        self.show_details_view(period, origin="history")

    def open_history_export(self):
        self.on_export_clicked(None)

    # ==========================================
    # TARIFFS VIEW
    # ==========================================
    def build_tariffs_view(self):
        self.tariffs = GtkTariffs(self.workflows, self)
        self.stack.add_named(self.tariffs.widget, "tariffs")

    def refresh_tariffs(self):
        self.tariffs.refresh()

    def submit_tariff_form(self, command):
        editor = self.tariffs.active_editor
        try:
            result = self.workflows.submit_tariffs(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.tariffs.focus_field(problem.field):
                        break
            self.show_error_dialog("Помилка", str(error),
                                   transient_for=editor.window if editor is not None and editor.live else self.win)
            return
        if isinstance(result, RecalculationRequest):
            self.show_recalc_prompt_dialog(result, editor)
        else:
            self.tariffs.complete_editor(editor)
            self.show_info_dialog("Інформація", result.notice)
            self._apply_refreshes(result.refresh, result.tariff_refresh)

    def submit_quantity_defaults_form(self, command):
        editor = self.tariffs.active_editor
        try:
            result = self.workflows.submit_quantity_defaults(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.tariffs.focus_field(problem.field):
                        break
            self.show_error_dialog("Помилка", str(error),
                                   transient_for=editor.window if editor is not None and editor.live else self.win)
            return
        self.tariffs.complete_editor(editor)
        self.show_info_dialog("Інформація", result.notice)
        self._apply_refreshes(result.refresh)

    def report_tariff_error(self, error):
        editor = self.tariffs.active_editor
        self.show_error_dialog("Помилка", str(error),
                                   transient_for=editor.window if editor is not None and editor.live else self.win)

    def show_recalc_prompt_dialog(self, request, editor=None):
        parent = editor.window if editor is not None and editor.live else self.win
        dialog = ModalWindow(title=request.title, transient_for=parent, modal=True)
        dialog.set_default_size(420, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)
        content.append(box)
        
        lbl = Gtk.Label(label=request.message)
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        # Left-aligned button container
        btn_box = actions()
        
        btn_yes = Gtk.Button(label=request.recalculate_label)
        btn_yes.add_css_class("btn-success")
        
        btn_no = Gtk.Button(label=request.save_only_label)
        btn_no.add_css_class("btn-secondary")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_yes.set_halign(Gtk.Align.END)
        btn_box.append(btn_yes)
        btn_no.set_halign(Gtk.Align.END)
        btn_box.append(btn_no)
        btn_cancel.set_halign(Gtk.Align.END)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        terminal = False
        parent_handler = parent.connect("unrealize", lambda _parent: dialog.destroy())

        def cleanup(_dialog):
            nonlocal terminal
            if parent.handler_is_connected(parent_handler):
                parent.disconnect(parent_handler)
            if not terminal:
                terminal = True
                self.workflows.cancel_confirmation(request.token)

        def resolve(recalculate):
            nonlocal terminal
            if terminal:
                return
            try:
                result = self.workflows.resolve_tariff_recalculation(request.token, recalculate)
            except DesktopWorkflowError as error:
                terminal = True
                dialog.destroy()
                self.show_error_dialog("Помилка", str(error),
                                       transient_for=editor.window if editor is not None and editor.live else self.win)
                return
            terminal = True
            dialog.destroy()
            self.tariffs.complete_editor(editor)
            self.show_info_dialog("Успішно", result.notice)
            self._apply_refreshes(result.refresh, result.tariff_refresh)

        def cancel(_button):
            dialog.destroy()

        btn_yes.connect("clicked", lambda _button: resolve(True))
        btn_no.connect("clicked", lambda _button: resolve(False))
        btn_cancel.connect("clicked", cancel)
        dialog.connect("hide", cleanup)
        dialog.connect("unrealize", cleanup)
        
        dialog.present()

    # ==========================================
    # ACTION DIALOGS & HANDLERS
    # ==========================================
    def on_register_readings_clicked(self, btn):
        self.show_readings_entry_dialog(None)

    def on_edit_reading_clicked(self, period):
        self.show_readings_entry_dialog(period)

    def show_readings_entry_dialog(self, period=None, *, require_editable=False):
        if not self._workspace_actions_allowed():
            return
        title = "Редагування показників" if period else "Зареєструвати показники"
        try:
            form = self.workflows.period_form(period)
        except DesktopWorkflowError as error:
            if require_editable:
                raise
            self.show_error_dialog("Помилка", str(error))
            return
        if require_editable and form.mode is not PeriodFormMode.CREATE:
            raise ValueError("Цей період уже збережено. Оновіть дані та спробуйте знову.")

        dialog = ModalWindow(title=title, transient_for=self.win, modal=True)
        dialog.set_default_size(450, -1)

        period_form = None

        def submit(command):
            try:
                result = self.workflows.submit_period(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ConflictError):
                    period_form.mark_stale()
                if isinstance(error, ValidationError):
                    for problem in error.fields:
                        if period_form.focus_field(problem.field):
                            break
                self.show_error_dialog("Помилка", str(error))
                return
            self._apply_refreshes(result.refresh)
            if require_editable:
                self.refresh_meters()
            dialog.destroy()

        period_form = GtkPeriodForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(period_form.widget)
        dialog.present()

    def on_enter_billed_clicked(self, period, service):
        try:
            form = self.workflows.billed_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        dialog = ModalWindow(
            title=f"Нарахування — {form.utility_title}",
            transient_for=self.win,
            modal=True,
        )
        dialog.set_default_size(350, -1)

        billed_form = None

        def submit(command):
            try:
                result = self.workflows.submit_billed(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    billed_form.focus_amount()
                self.show_error_dialog("Помилка", str(error))
                return
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        billed_form = GtkBilledForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(billed_form.widget)
        dialog.present()

    def on_pay_clicked(self, period, service):
        try:
            form = self.workflows.payment_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        
        dialog = ModalWindow(
            title=f"Сплатити — {form.utility_title}",
            transient_for=self.win,
            modal=True,
        )
        dialog.set_default_size(400, -1)

        payment_form = None

        def submit(command):
            try:
                result = self.workflows.submit_payment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError) and any(
                    problem.field == form.custom_amount.key
                    for problem in error.fields
                ):
                    payment_form.focus_custom_amount()
                self.show_error_dialog("Помилка", str(error))
                return
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        payment_form = GtkPaymentForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(payment_form.widget)
        dialog.present()

    def on_skip_clicked(self, period, service):
        try:
            result = self.workflows.skip_payment(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def on_cancel_skip_clicked(self, period, service):
        try:
            result = self.workflows.cancel_skip(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def on_cancel_payment_clicked(self, period, service):
        try:
            form = self.workflows.payment_cancellation_form(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=f"Скасувати оплату — {form.utility_title}",
            transient_for=self.win,
            modal=True,
        )
        dialog.set_default_size(430, -1)

        cancellation_form = None

        def submit(command):
            try:
                result = self.workflows.cancel_payment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    cancellation_form.focus_reason()
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        cancellation_form = GtkPaymentCancellationForm(
            form,
            submit,
            dialog.destroy,
        )
        dialog.get_content_area().append(cancellation_form.widget)
        dialog.present()

    def show_report_modal(self, period):
        if not self._workspace_actions_allowed():
            return
        try:
            screen = self.workflows.quick_report(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        
        dialog = ModalWindow(
            title=screen.window_title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(550, 690)
        
        context = screen.context
        def copy(text):
            if not self._validate_retained_context(context):
                return False
            self.effects.copy(text)
            return True
        report = GtkQuickReport(screen, copy)
        dialog.get_content_area().append(report.widget)

        dialog.present()

    # ==========================================
    # UTILITY DIALOGS
    # ==========================================
    def show_info_dialog(self, title, msg):
        dialog = ModalWindow(title=title, transient_for=self.win, modal=True)
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        content.append(box)
        
        lbl = Gtk.Label(label=msg)
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        btn_box = actions()
        
        btn_ok = Gtk.Button(label="OK")
        btn_ok.add_css_class("btn-secondary")
        btn_ok.connect("clicked", lambda x: dialog.destroy())
        btn_ok.set_halign(Gtk.Align.END)
        btn_box.append(btn_ok)
        box.append(btn_box)
        
        dialog.present()

    def show_error_dialog(self, title, msg, transient_for=None):
        LOGGER.error("%s: %s", title, msg)
        self.refresh_log_banner()
        dialog = ModalWindow(
            title=title,
            transient_for=transient_for or self.win,
            modal=True,
        )
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        content.append(box)
        
        lbl = Gtk.Label(label=f"❌ {msg}")
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        btn_box = actions()
        
        btn_ok = Gtk.Button(label="OK")
        btn_ok.add_css_class("btn-secondary")
        btn_ok.connect("clicked", lambda x: dialog.destroy())
        btn_ok.set_halign(Gtk.Align.END)
        btn_box.append(btn_ok)
        box.append(btn_box)
        
        dialog.present()

    # ==========================================
    # ACCOUNTS VIEW
    # ==========================================
    def refresh_meters(self):
        self.meters.refresh()
        self._refresh_household_selector()

    def build_accounts_view(self):
        self.accounts = GtkAccounts(self.workflows, self)
        self.stack.add_named(self.accounts.widget, "accounts")

    def refresh_accounts(self):
        self.accounts.refresh()

    def submit_account_form(self, command):
        try:
            result = self.workflows.submit_accounts(command)
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if self.accounts.focus_field(problem.field):
                        break
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        self._apply_refreshes(result.refresh)

    def open_balance_adjustment(self, account_key):
        self.on_adjust_balance_clicked(account_key)

    def on_adjust_balance_clicked(self, account_key):
        try:
            form = self.workflows.balance_adjustment_form(account_key)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return

        dialog = ModalWindow(
            title=f"Коригування балансу — {form.account_title}",
            transient_for=self.win,
            modal=True,
        )
        dialog.set_default_size(460, -1)

        adjustment_form = None

        def submit(command):
            try:
                result = self.workflows.submit_balance_adjustment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    for problem in error.fields:
                        if adjustment_form.focus_field(problem.field):
                            break
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self._apply_refreshes(result.refresh)
            dialog.destroy()

        adjustment_form = GtkBalanceAdjustmentForm(
            form,
            submit,
            dialog.destroy,
            lambda adjustment_id:
                self.on_cancel_balance_adjustment_clicked(
                    account_key,
                    adjustment_id,
                    dialog,
                ),
        )
        dialog.get_content_area().append(adjustment_form.widget)
        dialog.present()

    def on_cancel_balance_adjustment_clicked(
        self, account_key, adjustment_id, parent_dialog,
    ):
        try:
            form = self.workflows.balance_adjustment_form(account_key)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        if adjustment_id not in {
            adjustment.id for adjustment in form.adjustments
        }:
            self.show_error_dialog(
                "Помилка",
                "Коригування вже недоступне",
            )
            return
        dialog = ModalWindow(
            title="Скасувати коригування балансу",
            transient_for=parent_dialog,
            modal=True,
        )

        cancellation_form = None

        def submit(command):
            try:
                result = self.workflows.cancel_balance_adjustment(command)
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError):
                    cancellation_form.focus_reason()
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self._apply_refreshes(result.refresh)
            dialog.destroy()
            parent_dialog.destroy()

        cancellation_form = GtkBalanceAdjustmentCancellationForm(
            form,
            adjustment_id,
            submit,
        )
        dialog.get_content_area().append(cancellation_form.widget)
        dialog.present()

    def build_details_view(self):
        self.details = GtkDetails(self)
        self.stack.add_named(self.details.widget, "details")

    def show_details_view(self, period, origin="dashboard"):
        if not self._workspace_actions_allowed():
            return
        try:
            screen = self.workflows.details(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            self.switch_tab(origin)
            return

        self.details.show(screen)
        self.details_period = screen.period
        self.details_origin = origin
        self.active_tab = "details"
        self.stack.set_visible_child_name("details")
        for button in (self.btn_dash, self.btn_hist, self.btn_tariffs,
                       self.btn_accs, self.btn_meters, self.btn_services, self.btn_providers, self.btn_catalogue):
            button.remove_css_class("sidebar-button-active")
        self.btn_hist.add_css_class("sidebar-button-active")

    def close_details(self):
        self.switch_tab(self.details_origin, preserve_history=True)

    def on_export_clicked(self, btn):
        if not self._workspace_actions_allowed():
            return
        try:
            form = self.workflows.export_form()
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        
        dialog = ModalWindow(
            title=form.title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(350, -1)
        
        def submit(command):
            try:
                artifact = self.workflows.build_export(command)
            except DesktopWorkflowError as error:
                self.show_error_dialog(
                    "Помилка",
                    str(error),
                    transient_for=dialog,
                )
                return
            dialog.destroy()
            self.effects.save_export(self.win, artifact)

        export_form = GtkExportForm(form, submit, dialog.destroy)
        dialog.get_content_area().append(export_form.widget)
        
        dialog.present()

if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    GLib.set_application_name('UtilityTracker')
    try:
        sys.exit(run_gtk_application(
            sys.argv, database_path, DatabaseWriterLock, UtilityTrackerApp,
        ))
    except (DatabaseWriterLockError, ValueError) as error:
        LOGGER.error("%s", error)
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error
