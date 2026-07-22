import sys
import os
import logging

from app_logging import APP_LOGGER_NAME, get_log_path, get_log_status, mark_logs_seen, setup_logging
from paths import APP_ID, icon_source_path, linux_icon_dir, project_path

setup_logging()
LOGGER = logging.getLogger(APP_LOGGER_NAME)


import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, GLib, Gio, Pango

from application import (
    DesktopApplication,
    DesktopWorkflowError,
    RecalculationRequest,
    ValidationError,
    build_desktop_application,
)
from core.payments import PaymentAmountChoice
from ui.dialogs import ModalWindow
from ui.styles import CSS_STYLE, HISTORY_TONE_COLORS
from ui.widgets import create_string_dropdown


class UtilityTrackerApp(Gtk.Application):
    def __init__(self, desktop=None):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.FLAGS_NONE)
        desktop = desktop or build_desktop_application()
        if not isinstance(desktop, DesktopApplication):
            raise TypeError("desktop must be a DesktopApplication")
        self.workflows = desktop.workflows
        self.install_system_icon()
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
        except Exception as e:
            LOGGER.warning("Could not install system icon", exc_info=True)

    def do_activate(self):
        self.win = Gtk.ApplicationWindow(application=self)
        self.win.set_title("UtilityTracker")
        self.win.set_default_size(1200, 800)
        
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
        except Exception as e:
            LOGGER.warning("Could not set window icon", exc_info=True)
        
        # Load CSS
        css_provider = Gtk.CssProvider()
        css_provider.load_from_string(CSS_STYLE)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        
        self.build_ui()
        self.win.present()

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

    def build_ui(self):
        # Main layout: Sidebar + Content Stack
        main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.win.set_child(main_box)
        
        # Sidebar
        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        sidebar_box.add_css_class("sidebar")
        sidebar_box.set_size_request(200, -1)
        main_box.append(sidebar_box)
        
        # Brand Title inside the sidebar
        title_label = Gtk.Label(label="UtilityTracker")
        title_label.add_css_class("title")
        title_label.set_margin_top(16)
        title_label.set_margin_bottom(16)
        title_label.set_halign(Gtk.Align.CENTER)
        sidebar_box.append(title_label)
        
        # Helper to create sidebar button with symbolic icon
        def create_sidebar_btn(icon_name, text_label):
            btn = Gtk.Button()
            btn.add_css_class("sidebar-button")
            
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_halign(Gtk.Align.START)
            
            img = Gtk.Image.new_from_icon_name(icon_name)
            img.set_pixel_size(16)
            box.append(img)
            
            lbl = Gtk.Label(label=text_label)
            box.append(lbl)
            
            btn.set_child(box)
            return btn
        
        # Sidebar Navigation Buttons
        self.btn_dash = create_sidebar_btn("view-grid-symbolic", "Панель")
        self.btn_dash.add_css_class("sidebar-button-active")
        self.btn_dash.connect("clicked", lambda x: self.switch_tab("dashboard"))
        sidebar_box.append(self.btn_dash)
        
        self.btn_hist = create_sidebar_btn("document-open-recent-symbolic", "Історія")
        self.btn_hist.connect("clicked", lambda x: self.switch_tab("history"))
        sidebar_box.append(self.btn_hist)
        
        self.btn_tariffs = create_sidebar_btn("preferences-system-symbolic", "Тарифи")
        self.btn_tariffs.connect("clicked", lambda x: self.switch_tab("tariffs"))
        sidebar_box.append(self.btn_tariffs)
        
        self.btn_accs = create_sidebar_btn("view-list-symbolic", "Рахунки")
        self.btn_accs.connect("clicked", lambda x: self.switch_tab("accounts"))
        sidebar_box.append(self.btn_accs)
        
        # Spacer to push action button to the bottom (like LocalSend)
        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        sidebar_box.append(spacer)
        
        # Action button at the bottom of the sidebar
        btn_add = Gtk.Button()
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
        self.build_details_view()
        
        # Initial refresh
        self.refresh_dashboard()
        self.refresh_log_banner()
        GLib.timeout_add_seconds(3, self.refresh_log_banner)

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

    def switch_tab(self, tab_name):
        self.active_tab = tab_name
        self.stack.set_visible_child_name(tab_name)
        
        # Update sidebar styling
        self.btn_dash.remove_css_class("sidebar-button-active")
        self.btn_hist.remove_css_class("sidebar-button-active")
        self.btn_tariffs.remove_css_class("sidebar-button-active")
        self.btn_accs.remove_css_class("sidebar-button-active")
        
        if tab_name == "dashboard":
            self.btn_dash.add_css_class("sidebar-button-active")
            self.refresh_dashboard()
        elif tab_name == "history":
            self.btn_hist.add_css_class("sidebar-button-active")
            self.refresh_history()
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
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.dash_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.dash_box.add_css_class("dashboard-container")
        scroll.set_child(self.dash_box)
        
        self.stack.add_named(scroll, "dashboard")

    def refresh_dashboard(self):
        # Clear container
        self._clear_container(self.dash_box)
        self.dashboard_selected_amounts = {}
        self.dashboard_selected_checks = {}
            
        screen = self.workflows.dashboard()
        self.dashboard_selection_summary_label = screen.selection_summary_label
        
        # 1. Reminders
        for reminder in screen.reminders:
            banner_class = (
                "reminder-banner" if reminder.tone == "warning"
                else "reminder-banner-info"
            )
            banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            banner.add_css_class(banner_class)
            
            title = Gtk.Label(label=reminder.title)
            title.set_halign(Gtk.Align.START)
            title.add_css_class("banner-title")
            banner.append(title)
            
            msg = Gtk.Label(label=reminder.message)
            msg.set_halign(Gtk.Align.START)
            banner.append(msg)
            
            self.dash_box.append(banner)

        # Reconciliation total, shown only while at least one amount is selected.
        self.dashboard_total_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.dashboard_total_box.add_css_class("selection-total")
        self.dashboard_total_box.set_halign(Gtk.Align.FILL)
        self.dashboard_total_label = Gtk.Label()
        self.dashboard_total_label.set_halign(Gtk.Align.START)
        self.dashboard_total_label.set_hexpand(True)
        self.dashboard_total_box.append(self.dashboard_total_label)
        self.dashboard_total_box.set_visible(False)
        self.dash_box.append(self.dashboard_total_box)
            
        # 2. Main title for state
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        title_box.set_valign(Gtk.Align.CENTER)
        
        lbl_period = Gtk.Label(label=screen.title)
        lbl_period.set_halign(Gtk.Align.START)
        lbl_period.set_valign(Gtk.Align.CENTER)
        lbl_period.add_css_class("dashboard-section-title")
        lbl_period.set_hexpand(True)
        title_box.append(lbl_period)
        
        # Add share/report button
        if screen.show_quick_report:
            btn_share = Gtk.Button(label="Швидкий звіт")
            btn_share.add_css_class("btn-secondary")
            btn_share.set_valign(Gtk.Align.CENTER)
            btn_share.connect(
                "clicked", lambda _button, p=screen.period: self.show_report_modal(p)
            )
            title_box.append(btn_share)

        if screen.show_details:
            btn_details = Gtk.Button(label="Детально")
            btn_details.add_css_class("btn-secondary")
            btn_details.set_valign(Gtk.Align.CENTER)
            btn_details.set_margin_start(6)
            btn_details.connect(
                "clicked", lambda _button, p=screen.period:
                    self.show_details_view(p, origin="dashboard")
            )
            title_box.append(btn_details)
            
        self.dash_box.append(title_box)
        
        # Add spacer after title box for nice spacing before grid
        title_spacer = Gtk.Box()
        title_spacer.set_size_request(-1, 8)
        self.dash_box.append(title_spacer)
        
        if screen.empty_message:
            no_data = Gtk.Label(label=screen.empty_message)
            no_data.set_margin_top(40)
            self.dash_box.append(no_data)
            return
            
        # 3. Service Cards Grid (2 columns)
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(10)
        grid.set_row_homogeneous(True)
        grid.set_column_homogeneous(True)
        self.dash_box.append(grid)
        
        for index, card in enumerate(screen.cards):
            self.append_service_card(
                grid, index % 2, index // 2, screen.period, card
            )


    def append_service_card(self, grid, col, row, period, utility):
        service_key = utility.service_key
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        
        # Header (Title + Status Badge)
        h_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        h_box.add_css_class("card-header")
        h_box.set_valign(Gtk.Align.CENTER)
        
        lbl_title = Gtk.Label(label=utility.title)
        lbl_title.add_css_class("card-title")
        lbl_title.set_hexpand(True)
        lbl_title.set_halign(Gtk.Align.START)
        lbl_title.set_valign(Gtk.Align.CENTER)
        h_box.append(lbl_title)
        
        # Badge
        badge = Gtk.Label()
        badge.set_valign(Gtk.Align.CENTER)
        badge.set_label(utility.status_label)
        badge.add_css_class(f"status-badge-{utility.status_tone}")
        h_box.append(badge)
        
        card.append(h_box)
        
        # Content
        lbl_desc = Gtk.Label(label=utility.description)
        lbl_desc.set_halign(Gtk.Align.START)
        card.append(lbl_desc)
        
        # Account Number
        if utility.account_number:
            lbl_acc = Gtk.Label(label=f"Особовий рахунок: {utility.account_number}")
            lbl_acc.add_css_class("value-label")
            lbl_acc.set_halign(Gtk.Align.START)
            card.append(lbl_acc)
        if utility.account_balance_display:
            lbl_balance = Gtk.Label(label=utility.account_balance_display)
            lbl_balance.add_css_class("value-label")
            lbl_balance.set_halign(Gtk.Align.START)
            card.append(lbl_balance)
        
        amount_checks = []

        def append_amount_row(amount_model):
            amount = amount_model.value
            amount_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            amount_box.add_css_class("amount-row")
            if amount is None:
                amount_box.add_css_class("amount-row-unavailable")

            check = Gtk.CheckButton()
            check.set_tooltip_text("Додати суму до підсумку")
            check.set_sensitive(amount_model.selectable)
            amount_checks.append(check)
            amount_box.append(check)

            title_label = Gtk.Label(label=f"{amount_model.label}:")
            title_label.add_css_class("value-label")
            amount_box.append(title_label)

            value_label = Gtk.Label(label=f" {amount_model.display}")
            value_label.add_css_class("bold-value")
            value_label.set_hexpand(True)
            value_label.set_halign(Gtk.Align.START)
            amount_box.append(value_label)

            copy_button = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
            copy_button.add_css_class("copy-amount-button")
            copy_button.set_tooltip_text("Копіювати суму")
            copy_button.set_sensitive(amount_model.copyable)
            if amount_model.copyable:
                copy_button.connect("clicked", lambda _button, value=amount: self.copy_amount(value))
                check.connect(
                    "toggled",
                    lambda button, value=amount: self.on_dashboard_amount_toggled(
                        button, service_key, value, amount_checks
                    ),
                )
                row_click = Gtk.GestureClick()
                row_click.connect(
                    "released",
                    lambda _gesture, _presses, _x, _y: check.set_active(
                        not check.get_active()
                    ),
                )
                amount_box.add_controller(row_click)
            amount_box.append(copy_button)
            card.append(amount_box)

        for amount in utility.amounts:
            append_amount_row(amount)
        
        # Buttons Box
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_margin_top(10)
        card.append(btn_box)
        
        handlers = {
            "billed": self.on_enter_billed_clicked,
            "pay": self.on_pay_clicked,
            "skip": self.on_skip_clicked,
            "reset_payment": self.on_reset_payment_clicked,
            "restore_charge": self.on_restore_charge_clicked,
            "cancel_payment": self.on_cancel_payment_clicked,
        }
        for action in utility.actions:
            button = Gtk.Button(label=action.label)
            button.add_css_class(f"btn-{action.tone}")
            button.connect(
                "clicked",
                lambda _button, handler=handlers[action.key],
                    p=period, s=service_key: handler(p, s),
            )
            btn_box.append(button)
            
        grid.attach(card, col, row, 1, 1)

    def copy_amount(self, amount):
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set(f"{amount:.2f}")

    def on_dashboard_amount_toggled(self, check, service_key, amount, card_checks):
        if check.get_active():
            for other_check in card_checks:
                if other_check is not check and other_check.get_active():
                    other_check.set_active(False)
            self.dashboard_selected_checks[service_key] = check
            self.dashboard_selected_amounts[service_key] = amount
        elif self.dashboard_selected_checks.get(service_key) is check:
            self.dashboard_selected_checks.pop(service_key, None)
            self.dashboard_selected_amounts.pop(service_key, None)

        total = sum(self.dashboard_selected_amounts.values())
        count = len(self.dashboard_selected_amounts)
        self.dashboard_total_label.set_markup(
            f"<b>{self.dashboard_selection_summary_label}: "
            f"{total:.2f} грн</b>  ({count})"
        )
        self.dashboard_total_box.set_visible(count > 0)

    # ==========================================
    # HISTORY VIEW
    # ==========================================
    def build_history_view(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.hist_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        self.hist_box.add_css_class("dashboard-container")
        scroll.set_child(self.hist_box)
        
        self.stack.add_named(scroll, "history")

    def refresh_history(self):
        # Clear container
        self._clear_container(self.hist_box)
            
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        
        screen = self.workflows.history()
        title = Gtk.Label(label=screen.title)
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        header_box.append(title)
        
        btn_export = Gtk.Button(label=screen.export_label)
        btn_export.add_css_class("btn-secondary")
        btn_export.set_valign(Gtk.Align.CENTER)
        btn_export.connect("clicked", self.on_export_clicked)
        header_box.append(btn_export)
        
        self.hist_box.append(header_box)
        
        if screen.empty_message:
            no_data = Gtk.Label(label=screen.empty_message)
            self.hist_box.append(no_data)
            return

        for period_model in screen.periods:
            period = period_model.period

            # Main card container (vertical box for structured rows)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card.add_css_class("card")
            
            # 1. Top row: Period, Total Money Summary, and Buttons
            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            top_row.set_valign(Gtk.Align.CENTER)
            card.append(top_row)
            
            lbl_p = Gtk.Label(label=period_model.title)
            lbl_p.add_css_class("card-title")
            lbl_p.set_hexpand(True)
            lbl_p.set_halign(Gtk.Align.START)
            top_row.append(lbl_p)
            
            lbl_totals = Gtk.Label()
            paid_total = GLib.markup_escape_text(period_model.paid_total_display)
            lbl_totals.set_markup(
                f"<span size='medium'>Сплачено: "
                f"<span foreground='#15803d'><b>{paid_total}</b></span></span>"
            )
            lbl_totals.set_margin_end(15)
            lbl_totals.set_valign(Gtk.Align.CENTER)
            top_row.append(lbl_totals)
            
            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            top_row.append(btn_box)
            
            handlers = {
                "details": lambda p: self.show_details_view(p, origin="history"),
                "edit": self.show_readings_entry_dialog,
                "delete": self.on_delete_reading_clicked,
            }
            for action in period_model.actions:
                button = Gtk.Button(label=action.label)
                button.add_css_class(f"btn-{action.tone}")
                button.set_sensitive(action.enabled)
                if action.disabled_reason:
                    button.set_tooltip_text(action.disabled_reason)
                button.connect(
                    "clicked",
                    lambda _button, handler=handlers[action.key], p=period:
                        handler(p),
                )
                btn_box.append(button)
            
            # 2. Bottom row: Individual service paid details
            bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=15)
            bottom_row.set_margin_top(4)
            card.append(bottom_row)
            
            def add_service_summary(box, summary):
                lbl = Gtk.Label()
                lbl.set_halign(Gtk.Align.START)
                title = GLib.markup_escape_text(summary.title)
                status = GLib.markup_escape_text(summary.status_text)
                lbl.set_markup(
                    f"<span size='small' foreground='{HISTORY_TONE_COLORS[summary.tone]}'>"
                    f"<b>{title}:</b> {status}</span>"
                )
                box.append(lbl)

            for summary in period_model.services:
                add_service_summary(bottom_row, summary)
            
            self.hist_box.append(card)

    # ==========================================
    # TARIFFS VIEW
    # ==========================================
    def build_tariffs_view(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.tariffs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        self.tariffs_box.add_css_class("dashboard-container")
        scroll.set_child(self.tariffs_box)
        
        self.stack.add_named(scroll, "tariffs")

    def refresh_tariffs(self):
        # Clear container
        self._clear_container(self.tariffs_box)
            
        title = Gtk.Label(label="Налаштування тарифів")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self.tariffs_box.append(title)
        
        self.tariff_form = self.workflows.tariff_form()
        
        # Grid of inputs
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(15)
        self.tariffs_box.append(grid)
        
        self.tariff_entries = {}
        
        for idx, field in enumerate(self.tariff_form.fields):
            label_text = field.label
            if field.unit:
                label_text += f" ({field.unit})"
            label_text += ":"
            lbl = Gtk.Label(label=label_text)
            lbl.set_halign(Gtk.Align.START)
            grid.attach(lbl, 0, idx, 1, 1)
            
            entry = Gtk.Entry()
            entry.set_text("" if field.initial is None else str(field.initial))
            grid.attach(entry, 1, idx, 1, 1)

            self.tariff_entries[field.key] = entry
            
        btn_save = Gtk.Button(label="Зберегти тарифи")
        btn_save.add_css_class("btn-primary")
        btn_save.connect("clicked", self.on_save_tariffs_clicked)
        self.tariffs_box.append(btn_save)

    def on_save_tariffs_clicked(self, btn):
        try:
            result = self.workflows.submit_tariffs(
                self.tariff_form.submission({
                    key: entry.get_text()
                    for key, entry in self.tariff_entries.items()
                })
            )
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if problem.field in self.tariff_entries:
                        self.tariff_entries[problem.field].grab_focus()
                        break
            self.show_error_dialog("Помилка", str(error))
            return
        if isinstance(result, RecalculationRequest):
            self.show_recalc_prompt_dialog(result)
        else:
            self.show_info_dialog("Інформація", result.notice)
            self.refresh_tariffs()

    def show_recalc_prompt_dialog(self, request):
        dialog = ModalWindow(
            title=request.title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(420, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        content.append(box)
        
        lbl = Gtk.Label(label=request.message)
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_yes = Gtk.Button(label=request.recalculate_label)
        btn_yes.add_css_class("btn-success")
        
        btn_no = Gtk.Button(label=request.save_only_label)
        btn_no.add_css_class("btn-secondary")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_yes)
        btn_box.append(btn_no)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def resolve(recalculate):
            try:
                result = self.workflows.resolve_tariff_recalculation(
                    request.token, recalculate,
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            dialog.destroy()
            if "tariffs" in result.refresh:
                self.refresh_tariffs()
            if "dashboard" in result.refresh:
                self.refresh_dashboard()
            if "history" in result.refresh:
                self.refresh_history()

        def cancel(_button):
            self.workflows.cancel_confirmation(request.token)
            dialog.destroy()

        def on_close(_dialog):
            self.workflows.cancel_confirmation(request.token)
            return False

        btn_yes.connect("clicked", lambda _button: resolve(True))
        btn_no.connect("clicked", lambda _button: resolve(False))
        btn_cancel.connect("clicked", cancel)
        dialog.connect("close-request", on_close)
        
        dialog.present()

    # ==========================================
    # ACTION DIALOGS & HANDLERS
    # ==========================================
    def on_register_readings_clicked(self, btn):
        self.show_readings_entry_dialog(None)

    def on_edit_reading_clicked(self, period):
        self.show_readings_entry_dialog(period)

    def show_readings_entry_dialog(self, period=None):
        title = "Редагування показників" if period else "Зареєструвати показники"
        dialog = ModalWindow(title=title, transient_for=self.win, modal=True)
        dialog.set_default_size(450, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        dialog.get_content_area().append(box)

        form = self.workflows.period_form(period)
        period_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        period_row.append(Gtk.Label(label="Період (РРРР-ММ):"))
        period_entry = Gtk.Entry()
        period_entry.set_text(form.period)
        period_entry.set_sensitive(form.period_editable)
        period_row.append(period_entry)
        box.append(period_row)

        entries = {}
        for group in form.groups:
            heading = Gtk.Label(label=group.title)
            heading.set_halign(Gtk.Align.START)
            heading.add_css_class("heading")
            box.append(heading)
            for field in group.fields:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                unit = f" ({field.unit})" if field.unit else ""
                label = Gtk.Label(label=f"{field.label}{unit}:")
                label.set_hexpand(True)
                label.set_halign(Gtk.Align.START)
                entry = Gtk.Entry()
                entry.set_sensitive(field.editable)
                if field.lock_reason:
                    entry.set_tooltip_text(field.lock_reason)
                if field.initial is not None:
                    entry.set_text(str(field.initial))
                row.append(label)
                row.append(entry)
                box.append(row)
                entries[field.key] = entry

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.START)
        buttons.set_margin_top(4)
        save = Gtk.Button(label="Зберегти")
        save.add_css_class("btn-primary")
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        buttons.append(save)
        buttons.append(cancel)
        box.append(buttons)

        def do_save(_button):
            try:
                result = self.workflows.submit_period(form.submission({
                    key: entry.get_text() for key, entry in entries.items()
                }))
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            if "dashboard" in result.refresh:
                self.refresh_dashboard()
            if "history" in result.refresh:
                self.refresh_history()
            dialog.destroy()

        save.connect("clicked", do_save)
        cancel.connect("clicked", lambda _button: dialog.destroy())
        dialog.present()

    def on_delete_reading_clicked(self, period):
        try:
            confirmation = self.workflows.delete_period_confirmation(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        dialog = ModalWindow(
            title=confirmation.title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(380, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(label=confirmation.message)
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_del = Gtk.Button(label=confirmation.confirm_label)
        btn_del.add_css_class("btn-warning")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_del)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def do_delete(_button):
            try:
                result = self.workflows.confirm_delete_period(
                    confirmation.token
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            if "dashboard" in result.refresh:
                self.refresh_dashboard()
            if "history" in result.refresh:
                self.refresh_history()
            dialog.destroy()
            
        def do_cancel(_button):
            self.workflows.cancel_confirmation(confirmation.token)
            dialog.destroy()

        btn_del.connect("clicked", do_delete)
        btn_cancel.connect("clicked", do_cancel)
        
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
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        unit = f" ({form.amount.unit})" if form.amount.unit else ""
        lbl = Gtk.Label(label=f"{form.amount.label}{unit}:")
        box.append(lbl)
        
        entry = Gtk.Entry()
        if form.amount.initial is not None:
            entry.set_text(str(form.amount.initial))
        box.append(entry)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_save = Gtk.Button(label="Зберегти")
        btn_save.add_css_class("btn-primary")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_save)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def do_save(_button):
            try:
                result = self.workflows.submit_billed(
                    form.submission(entry.get_text())
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            if "dashboard" in result.refresh:
                self.refresh_dashboard()
            if "history" in result.refresh:
                self.refresh_history()
            dialog.destroy()
                
        btn_save.connect("clicked", do_save)
        btn_cancel.connect("clicked", lambda _button: dialog.destroy())
        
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
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(label="Виберіть суму для оплати:")
        lbl.add_css_class("card-title")
        box.append(lbl)
        
        # Radio buttons (simulated with standard check buttons as group)
        option_buttons = {}
        first_button = None
        for option in form.options:
            button = Gtk.CheckButton(label=option.label)
            if first_button is None:
                first_button = button
            else:
                button.set_group(first_button)
            button.set_sensitive(option.available)
            button.set_active(option.selected)
            box.append(button)
            option_buttons[option.choice] = button
        
        custom_entry = Gtk.Entry()
        custom_entry.set_placeholder_text("Введіть суму...")
        custom_entry.set_sensitive(False)
        box.append(custom_entry)
        
        # Enable entry only when custom is selected
        def on_rad_toggled(btn):
            selected = next(
                option for option in form.options
                if option_buttons[option.choice].get_active()
            )
            custom_entry.set_sensitive(
                selected.enables_custom_amount
            )
        option_buttons[PaymentAmountChoice.CUSTOM].connect(
            "toggled", on_rad_toggled,
        )
        on_rad_toggled(None)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_submit = Gtk.Button(label="Підтвердити оплату")
        btn_submit.add_css_class("btn-primary")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_submit)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def do_submit(_button):
            choice = next(
                choice for choice, button in option_buttons.items()
                if button.get_active()
            )
            try:
                result = self.workflows.submit_payment(
                    form.submission(choice, custom_entry.get_text())
                )
            except DesktopWorkflowError as error:
                if isinstance(error, ValidationError) and any(
                    problem.field == form.custom_amount.key
                    for problem in error.fields
                ):
                    custom_entry.grab_focus()
                self.show_error_dialog("Помилка", str(error))
                return
            if "dashboard" in result.refresh:
                self.refresh_dashboard()
            if "history" in result.refresh:
                self.refresh_history()
            dialog.destroy()
            
        btn_submit.connect("clicked", do_submit)
        btn_cancel.connect("clicked", lambda _button: dialog.destroy())
        
        dialog.present()

    def on_skip_clicked(self, period, service):
        try:
            result = self.workflows.skip_payment(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        if "dashboard" in result.refresh:
            self.refresh_dashboard()
        if "history" in result.refresh:
            self.refresh_history()

    def on_reset_payment_clicked(self, period, service):
        try:
            result = self.workflows.reset_payment(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        if "dashboard" in result.refresh:
            self.refresh_dashboard()
        if "history" in result.refresh:
            self.refresh_history()

    def on_restore_charge_clicked(self, period, service):
        try:
            result = self.workflows.restore_skipped_charge(period, service)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        if "dashboard" in result.refresh:
            self.refresh_dashboard()
        if "history" in result.refresh:
            self.refresh_history()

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
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        dialog.get_content_area().append(box)

        payment_buttons = {}
        first = None
        for payment in form.payments:
            label = f"{payment.amount:.2f} грн"
            if payment.paid_date:
                label += f" — {payment.paid_date}"
            button = Gtk.CheckButton(label=label)
            if first is None:
                first = button
                button.set_active(True)
            else:
                button.set_group(first)
            payment_buttons[payment.id] = button
            box.append(button)

        reason = Gtk.Entry()
        reason.set_placeholder_text("Причина скасування")
        box.append(reason)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        confirm = Gtk.Button(label="Скасувати оплату")
        confirm.add_css_class("btn-warning")
        close = Gtk.Button(label="Назад")
        close.add_css_class("btn-secondary")
        buttons.append(confirm)
        buttons.append(close)
        box.append(buttons)

        def submit(_button):
            payment_id = next(
                key for key, button in payment_buttons.items()
                if button.get_active()
            )
            try:
                result = self.workflows.cancel_payment(
                    form.submission(payment_id, reason.get_text())
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self.refresh_dashboard()
            self.refresh_history()
            dialog.destroy()

        confirm.connect("clicked", submit)
        close.connect("clicked", lambda _button: dialog.destroy())
        dialog.present()

    def show_report_modal(self, period):
        try:
            screen = self.workflows.quick_report(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        
        dialog = ModalWindow(
            title=screen.window_title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(550, 690)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        content.append(box)
        
        title = Gtk.Label(label=screen.title)
        title.add_css_class("dashboard-section-title")
        title.set_halign(Gtk.Align.START)
        box.append(title)
        
        # Scrollable container for cards
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        box.append(scroll)
        
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        scroll.set_child(list_box)
        
        # Helper to create a unified service card in the modal
        def create_service_card(card_title_text):
            card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            card_box.add_css_class("card")
            
            lbl_title = Gtk.Label(label=card_title_text)
            lbl_title.add_css_class("card-title")
            lbl_title.set_halign(Gtk.Align.START)
            card_box.append(lbl_title)
            
            list_box.append(card_box)
            return card_box

        # Helper to add copyable item rows inside a service card
        def add_copy_item(card_box, label_text, display_text, copy_data):
            item_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            item_box.set_margin_bottom(6)
            
            if label_text:
                lbl_label = Gtk.Label(label=label_text)
                lbl_label.add_css_class("value-label")
                lbl_label.set_halign(Gtk.Align.START)
                item_box.append(lbl_label)
                
            h_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            h_box.set_valign(Gtk.Align.CENTER)
            item_box.append(h_box)
            
            lbl_text = Gtk.Label(label=display_text)
            lbl_text.set_hexpand(True)
            lbl_text.set_halign(Gtk.Align.START)
            lbl_text.set_selectable(True)
            h_box.append(lbl_text)
            
            btn_copy = Gtk.Button(label=screen.copy_label)
            btn_copy.add_css_class("btn-secondary")
            btn_copy.set_valign(Gtk.Align.CENTER)
            
            def do_copy(btn):
                clipboard = self.win.get_clipboard()
                clipboard.set(str(copy_data))
                # Micro-animation
                btn.set_label(screen.copied_label)
                GLib.timeout_add(
                    1500,
                    lambda: btn.set_label(screen.copy_label) or False,
                )
                
            btn_copy.connect("clicked", do_copy)
            h_box.append(btn_copy)
            
            card_box.append(item_box)

        for report_card in screen.cards:
            card = create_service_card(report_card.title)
            for item in report_card.items:
                add_copy_item(card, item.label, item.text, item.text)

        dialog.present()

    # ==========================================
    # UTILITY DIALOGS
    # ==========================================
    def show_info_dialog(self, title, msg):
        dialog = ModalWindow(title=title, transient_for=self.win, modal=True)
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(label=msg)
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_ok = Gtk.Button(label="OK")
        btn_ok.add_css_class("btn-secondary")
        btn_ok.connect("clicked", lambda x: dialog.destroy())
        btn_box.append(btn_ok)
        box.append(btn_box)
        
        dialog.present()

    def show_error_dialog(self, title, msg):
        LOGGER.error("%s: %s", title, msg)
        self.refresh_log_banner()
        dialog = ModalWindow(title=title, transient_for=self.win, modal=True)
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(label=f"❌ {msg}")
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_ok = Gtk.Button(label="OK")
        btn_ok.add_css_class("btn-secondary")
        btn_ok.connect("clicked", lambda x: dialog.destroy())
        btn_box.append(btn_ok)
        box.append(btn_box)
        
        dialog.present()

    # ==========================================
    # ACCOUNTS VIEW
    # ==========================================
    def build_accounts_view(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.accounts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        self.accounts_box.add_css_class("dashboard-container")
        scroll.set_child(self.accounts_box)
        
        self.stack.add_named(scroll, "accounts")

    def refresh_accounts(self):
        # Clear container
        self._clear_container(self.accounts_box)
            
        title = Gtk.Label(label="Особові рахунки")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self.accounts_box.append(title)
        
        self.account_form = self.workflows.account_form()
        
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(15)
        self.accounts_box.append(grid)
        
        self.account_entries = {}
        
        for idx, field in enumerate(self.account_form.fields):
            lbl = Gtk.Label(label=f"{field.label} (Особовий рахунок):")
            lbl.set_halign(Gtk.Align.START)
            grid.attach(lbl, 0, idx, 1, 1)
            
            entry = Gtk.Entry()
            entry.set_text(field.initial)
            entry.set_hexpand(True) # Automatically expand to the full width
            grid.attach(entry, 1, idx, 1, 1)

            adjust_button = Gtk.Button(label="Скоригувати баланс")
            adjust_button.add_css_class("btn-secondary")
            adjust_button.connect(
                "clicked",
                lambda _button, account_key=field.account_key:
                    self.on_adjust_balance_clicked(account_key),
            )
            grid.attach(adjust_button, 2, idx, 1, 1)
            
            self.account_entries[field.key] = entry
            
        btn_save = Gtk.Button(label="Зберегти рахунки")
        btn_save.add_css_class("btn-primary")
        btn_save.connect("clicked", self.on_save_accounts_clicked)
        self.accounts_box.append(btn_save)

    def on_save_accounts_clicked(self, btn):
        try:
            result = self.workflows.submit_accounts(
                self.account_form.submission({
                    key: entry.get_text()
                    for key, entry in self.account_entries.items()
                })
            )
        except DesktopWorkflowError as error:
            if isinstance(error, ValidationError):
                for problem in error.fields:
                    if problem.field in self.account_entries:
                        self.account_entries[problem.field].grab_focus()
                        break
            self.show_error_dialog("Помилка", str(error))
            return
        self.show_info_dialog("Успішно", result.notice)
        if "accounts" in result.refresh:
            self.refresh_accounts()
        if "dashboard" in result.refresh:
            self.refresh_dashboard()
        if "details" in result.refresh and self.active_tab == "details":
            self.show_details_view(self.details_period, self.details_origin)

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
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        dialog.get_content_area().append(box)

        balance = Gtk.Label(label=f"Поточний баланс: {form.current_balance:.2f} грн")
        balance.set_halign(Gtk.Align.START)
        box.append(balance)

        period = Gtk.Entry()
        period.set_text(form.effective_period)
        period.set_placeholder_text("Період РРРР-ММ")
        box.append(period)

        credit = Gtk.CheckButton(label="Переплата")
        debt = Gtk.CheckButton(label="Борг")
        debt.set_group(credit)
        credit.set_active(True)
        box.append(credit)
        box.append(debt)

        amount = Gtk.Entry()
        amount.set_placeholder_text("Сума, грн")
        box.append(amount)
        reason = Gtk.Entry()
        reason.set_placeholder_text("Причина коригування")
        box.append(reason)

        if form.adjustments:
            history_title = Gtk.Label(label="Активні коригування:")
            history_title.set_halign(Gtk.Align.START)
            history_title.add_css_class("card-title")
            box.append(history_title)
            for adjustment in form.adjustments:
                row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                )
                label = Gtk.Label(label=(
                    f"{adjustment.period}: {adjustment.amount:+.2f} грн — "
                    f"{adjustment.reason}"
                ))
                label.set_hexpand(True)
                label.set_halign(Gtk.Align.START)
                row.append(label)
                cancel_adjustment = Gtk.Button(label="Скасувати")
                cancel_adjustment.add_css_class("btn-warning")
                cancel_adjustment.connect(
                    "clicked",
                    lambda _button, adjustment_id=adjustment.id:
                        self.on_cancel_balance_adjustment_clicked(
                            account_key, adjustment_id, dialog,
                        ),
                )
                row.append(cancel_adjustment)
                box.append(row)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        save = Gtk.Button(label="Зберегти коригування")
        save.add_css_class("btn-primary")
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        buttons.append(save)
        buttons.append(cancel)
        box.append(buttons)

        def submit(_button):
            try:
                result = self.workflows.submit_balance_adjustment(
                    form.submission(
                        "credit" if credit.get_active() else "debt",
                        amount.get_text(), reason.get_text(), period.get_text(),
                    )
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self.refresh_accounts()
            self.refresh_dashboard()
            self.refresh_history()
            dialog.destroy()

        save.connect("clicked", submit)
        cancel.connect("clicked", lambda _button: dialog.destroy())
        dialog.present()

    def on_cancel_balance_adjustment_clicked(
        self, account_key, adjustment_id, parent_dialog,
    ):
        form = self.workflows.balance_adjustment_form(account_key)
        dialog = ModalWindow(
            title="Скасувати коригування балансу",
            transient_for=self.win,
            modal=True,
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        dialog.get_content_area().append(box)
        reason = Gtk.Entry()
        reason.set_placeholder_text("Причина скасування")
        box.append(reason)
        confirm = Gtk.Button(label="Скасувати коригування")
        confirm.add_css_class("btn-warning")
        box.append(confirm)

        def submit(_button):
            try:
                result = self.workflows.cancel_balance_adjustment(
                    form.cancellation(adjustment_id, reason.get_text())
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.show_info_dialog("Успішно", result.notice)
            self.refresh_accounts()
            self.refresh_dashboard()
            self.refresh_history()
            dialog.destroy()
            parent_dialog.destroy()

        confirm.connect("clicked", submit)
        dialog.present()

    def build_details_view(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        
        self.details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        self.details_box.add_css_class("dashboard-container")
        scroll.set_child(self.details_box)
        
        self.stack.add_named(scroll, "details")
    def show_details_view(self, period, origin="dashboard"):
        self.details_period = period
        self.details_origin = origin
        self.active_tab = "details"
        self.stack.set_visible_child_name("details")

        for button in (self.btn_dash, self.btn_hist, self.btn_tariffs, self.btn_accs):
            button.remove_css_class("sidebar-button-active")
        self._clear_container(self.details_box)

        try:
            screen = self.workflows.details(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            self.switch_tab(origin)
            return

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=15)
        header_box.add_css_class("details-header-box")
        btn_back = Gtk.Button(label=screen.back_label)
        btn_back.add_css_class("btn-secondary")
        btn_back.connect(
            "clicked", lambda _button: self.switch_tab(self.details_origin)
        )
        header_box.append(btn_back)

        lbl_title = Gtk.Label(label=screen.title)
        lbl_title.add_css_class("dashboard-section-title")
        lbl_title.set_hexpand(True)
        lbl_title.set_halign(Gtk.Align.START)
        header_box.append(lbl_title)
        self.details_box.append(header_box)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        self.details_box.append(notebook)

        def make_cell(text, is_header=False, is_bold=False):
            label = Gtk.Label(label=str(text))
            label.set_halign(Gtk.Align.START)
            label.set_xalign(0)
            label.set_valign(Gtk.Align.CENTER)
            label.set_hexpand(True)
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            if is_header:
                label.add_css_class("details-grid-header")
            elif is_bold:
                label.add_css_class("details-grid-cell-bold")
            else:
                label.add_css_class("details-grid-cell")
            return label

        def append_table(container, table):
            grid = Gtk.Grid()
            grid.add_css_class("details-grid")
            grid.set_row_spacing(2)
            grid.set_column_spacing(2)
            container.append(grid)
            for column, heading in enumerate(table.headers):
                grid.attach(
                    make_cell(heading, is_header=True), column, 0, 1, 1
                )
            for row, row_model in enumerate(table.rows, start=1):
                for column, value in enumerate(row_model.values):
                    grid.attach(
                        make_cell(value, is_bold=row_model.role == "total"),
                        column, row, 1, 1,
                    )

        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        summary.set_margin_start(10)
        summary.set_margin_end(10)
        summary.set_margin_top(15)
        summary.set_margin_bottom(10)
        summary_title = Gtk.Label(label="Зведена таблиця рахунків")
        summary_title.add_css_class("details-tab-title")
        summary_title.set_halign(Gtk.Align.START)
        summary.append(summary_title)
        append_table(summary, screen.summary)

        settlements_title = Gtk.Label(label="Оплати та баланс")
        settlements_title.add_css_class("details-tab-title")
        settlements_title.set_halign(Gtk.Align.START)
        settlements_title.set_margin_top(12)
        summary.append(settlements_title)
        append_table(summary, screen.settlements)
        notebook.append_page(summary, Gtk.Label(label="Зведена"))

        for utility in screen.utilities:
            tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            tab.set_margin_start(10)
            tab.set_margin_end(10)
            tab.set_margin_top(15)
            tab.set_margin_bottom(10)

            title = Gtk.Label(label=utility.title)
            title.add_css_class("details-tab-title")
            title.set_halign(Gtk.Align.START)
            tab.append(title)

            if utility.account_text:
                account = Gtk.Label(label=utility.account_text)
                account.add_css_class("value-label")
                account.set_halign(Gtk.Align.START)
                tab.append(account)
            if utility.readings:
                append_table(tab, utility.readings)
            if utility.calculation:
                append_table(tab, utility.calculation)
            elif utility.calculation_message:
                info = Gtk.Label(label=utility.calculation_message)
                info.set_halign(Gtk.Align.START)
                info.set_wrap(True)
                info.add_css_class("value-label")
                tab.append(info)

            totals = Gtk.Grid()
            totals.add_css_class("details-grid")
            totals.set_row_spacing(2)
            totals.set_column_spacing(2)
            tab.append(totals)
            for row, (label, value) in enumerate(utility.totals):
                totals.attach(make_cell(label, is_bold=True), 0, row, 1, 1)
                totals.attach(make_cell(value), 1, row, 1, 1)

            notebook.append_page(tab, Gtk.Label(label=utility.title))

    def on_export_clicked(self, btn):
        try:
            form = self.workflows.export_form()
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", str(error))
            return
        
        dialog = ModalWindow(
            title=form.title, transient_for=self.win, modal=True,
        )
        dialog.set_default_size(350, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl_msg = Gtk.Label(label=form.prompt)
        lbl_msg.set_halign(Gtk.Align.START)
        box.append(lbl_msg)
        
        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(10)
        box.append(grid)
        
        lbl_start = Gtk.Label(label="Початковий місяць:")
        lbl_start.set_halign(Gtk.Align.START)
        grid.attach(lbl_start, 0, 0, 1, 1)
        
        combo_start = create_string_dropdown(form.periods)
        grid.attach(combo_start, 1, 0, 1, 1)
        
        lbl_end = Gtk.Label(label="Кінцевий місяць:")
        lbl_end.set_halign(Gtk.Align.START)
        grid.attach(lbl_end, 0, 1, 1, 1)
        
        combo_end = create_string_dropdown(form.periods)
        grid.attach(combo_end, 1, 1, 1, 1)
        
        # Set defaults: last 12 months range
        default_start_idx = form.periods.index(form.default_start)
        default_end_idx = form.periods.index(form.default_end)
        combo_start.set_selected(default_start_idx)
        combo_end.set_selected(default_end_idx)
        
        lbl_format = Gtk.Label(
            label=form.format_text
        )
        lbl_format.set_halign(Gtk.Align.START)
        lbl_format.add_css_class("value-label")
        box.append(lbl_format)
        
        # Action buttons
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        box.append(btn_box)
        
        btn_export = Gtk.Button(label=form.export_label)
        btn_export.add_css_class("btn-primary")
        btn_box.append(btn_export)
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        btn_box.append(btn_cancel)
        
        def do_export(b):
            start_item = combo_start.get_selected_item()
            end_item = combo_end.get_selected_item()
            start_p = start_item.get_string() if start_item else None
            end_p = end_item.get_string() if end_item else None
            
            try:
                artifact = self.workflows.build_export(
                    form.submission(start_p, end_p)
                )
            except DesktopWorkflowError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            dialog.destroy()
            self.run_export_file_chooser(artifact)
            
        btn_export.connect("clicked", do_export)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def run_export_file_chooser(self, artifact):
        """Opens a native Save file dialog using the modern Gtk.FileDialog API
        (replaces the deprecated Gtk.FileChooserDialog).
        """
        file_dialog = Gtk.FileDialog()
        file_dialog.set_title("Зберегти звіт Excel")

        # Add .xlsx filter
        filters = Gio.ListStore.new(Gtk.FileFilter)
        xlsx_filter = Gtk.FileFilter()
        xlsx_filter.set_name("Excel файли (*.xlsx)")
        xlsx_filter.add_suffix("xlsx")
        filters.append(xlsx_filter)
        file_dialog.set_filters(filters)

        # Suggest filename
        file_dialog.set_initial_name(artifact.suggested_filename)

        def on_save_done(dialog, result):
            try:
                gfile = dialog.save_finish(result)
                if gfile:
                    file_path = gfile.get_path()
                    if not file_path:
                        self.show_error_dialog(
                            "Помилка експорту",
                            "Підтримується збереження лише в локальний файл.",
                        )
                        return
                    if not file_path.lower().endswith(".xlsx"):
                        file_path += ".xlsx"
                    self.export_to_excel(artifact, file_path)
            except GLib.Error:
                pass  # User cancelled

        file_dialog.save(self.win, None, on_save_done)


    def export_to_excel(self, artifact, filepath):
        try:
            artifact.workbook.save(filepath)
            self.show_info_dialog(
                "Успішно", f"Звіт успішно експортовано в файл:\n{filepath}"
            )
        except Exception as error:
            self.show_error_dialog(
                "Помилка експорту", f"Не вдалося виконати експорт:\n{error}"
            )

if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    GLib.set_application_name('UtilityTracker')
    app = UtilityTrackerApp()
    sys.exit(app.run(sys.argv))
