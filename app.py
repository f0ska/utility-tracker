import sys
import os
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation

from app_logging import APP_LOGGER_NAME, get_log_path, get_log_status, mark_logs_seen, setup_logging
from paths import APP_ID, icon_source_path, linux_icon_dir, project_path

setup_logging()
LOGGER = logging.getLogger(APP_LOGGER_NAME)


def money_value(value):
    return value if value is not None else 0.0


def format_money(value):
    return f"{money_value(value):.2f} грн"


def parse_decimal_amount(value):
    """Parse an exact decimal amount entered with either a comma or a dot."""
    try:
        return Decimal(value.strip().replace(",", "."))
    except InvalidOperation as error:
        raise ValueError("Invalid decimal amount") from error


def _entry_decimal(entries, service_key, field_kind, field_key):
    entry = entries.get((service_key, field_kind, field_key))
    if entry is None or not entry.get_text().strip():
        return None
    return parse_decimal_amount(entry.get_text())


import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, GLib, Gio, Pango

from application import build_application_services
from core.period_workflow import (
    BilledUpdate,
    CalculationDetailsStatus,
    IncompleteMeterReadingsError,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    validate_complete_meter_readings,
)
from core.reminders import ReminderKind
from core.services import BillingMode, PaymentStatus
from core.payments import PaymentAmountChoice
from core.tariff_settings import (
    TariffSettingKind,
    collect_tariff_setting_changes,
)
from constants import UKR_MONTHS, STATUS_LABELS
from ui.dialogs import ModalWindow
from ui.formatting import format_decimal
from ui.styles import CSS_STYLE
from ui.widgets import create_string_dropdown
from presentation.quick_report import build_quick_report


class UtilityTrackerApp(Gtk.Application):
    def __init__(self, services=None):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.services = services or build_application_services()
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

    @staticmethod
    def _format_period_name(period):
        """Converts 'YYYY-MM' into a localized Ukrainian string like 'Травень 2026'."""
        try:
            dt = datetime.strptime(period, "%Y-%m")
            return f"{UKR_MONTHS[dt.month]} {dt.year}"
        except Exception:
            return period

    @staticmethod
    def _previous_month_period():
        """Returns the period users usually submit readings for: previous month."""
        now = datetime.now()
        year = now.year
        month = now.month - 1
        if month == 0:
            month = 12
            year -= 1
        return f"{year:04d}-{month:02d}"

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
            
        # Get period (current month)
        now_period = datetime.now().strftime("%Y-%m")
        available_periods = self.services.list_periods()
        has_period = now_period in available_periods
        
        # If no reading for current, fallback to latest available month to display something
        if not has_period and available_periods:
            now_period = available_periods[0]
            has_period = True
        period_details = (
            self.services.period_details(now_period) if has_period else None
        )
        
        # 1. Reminders
        reminders = self.services.reminders()
        for r in reminders:
            banner_class = "reminder-banner" if r.kind is ReminderKind.READINGS_MISSING else "reminder-banner-info"
            banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            banner.add_css_class(banner_class)
            
            title = Gtk.Label(label=r.title)
            title.set_halign(Gtk.Align.START)
            title.add_css_class("banner-title")
            banner.append(title)
            
            msg = Gtk.Label(label=r.message)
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
        
        lbl_period = Gtk.Label(label=f"Поточний стан на {self._format_period_name(now_period)}")
        lbl_period.set_halign(Gtk.Align.START)
        lbl_period.set_valign(Gtk.Align.CENTER)
        lbl_period.add_css_class("dashboard-section-title")
        lbl_period.set_hexpand(True)
        title_box.append(lbl_period)
        
        # Add share/report button
        if period_details and any(
            utility.readings for utility in period_details.utilities
        ):
            btn_share = Gtk.Button(label="Швидкий звіт")
            btn_share.add_css_class("btn-secondary")
            btn_share.set_valign(Gtk.Align.CENTER)
            btn_share.connect("clicked", lambda x, p=now_period: self.show_report_modal(p))
            title_box.append(btn_share)

        if period_details:
            btn_details = Gtk.Button(label="Детально")
            btn_details.add_css_class("btn-secondary")
            btn_details.set_valign(Gtk.Align.CENTER)
            btn_details.set_margin_start(6)
            btn_details.connect("clicked", lambda x, p=now_period: self.show_details_view(p, origin="dashboard"))
            title_box.append(btn_details)
            
        self.dash_box.append(title_box)
        
        # Add spacer after title box for nice spacing before grid
        title_spacer = Gtk.Box()
        title_spacer.set_size_request(-1, 8)
        self.dash_box.append(title_spacer)
        
        if not has_period:
            no_data = Gtk.Label(label="Немає даних за цей період. Скористайтеся кнопкою «+ Показники» в бічній панелі ліворуч!")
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
        
        for index, utility in enumerate(self.services.period_utilities(now_period)):
            self.append_service_card(
                grid, index % 2, index // 2, now_period, utility
            )


    def append_service_card(self, grid, col, row, period, utility):
        service_key = utility.key
        status = utility.payment_status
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
        if status == 1:
            badge.set_label("Сплачено")
            badge.add_css_class("status-badge-paid")
        elif status == 2:
            badge.set_label("Аванс / Пропуск")
            badge.add_css_class("status-badge-prepaid")
        else:
            badge.set_label("Не сплачено")
            badge.add_css_class("status-badge-unpaid")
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
        
        amount_checks = []

        def append_amount_row(label, amount):
            amount_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            amount_box.add_css_class("amount-row")
            if amount is None:
                amount_box.add_css_class("amount-row-unavailable")

            check = Gtk.CheckButton()
            check.set_tooltip_text("Додати суму до підсумку")
            check.set_sensitive(amount is not None)
            amount_checks.append(check)
            amount_box.append(check)

            title_label = Gtk.Label(label=label)
            title_label.add_css_class("value-label")
            amount_box.append(title_label)

            value_text = f" {amount:.2f} грн" if amount is not None else " -- грн"
            value_label = Gtk.Label(label=value_text)
            value_label.add_css_class("bold-value")
            value_label.set_hexpand(True)
            value_label.set_halign(Gtk.Align.START)
            amount_box.append(value_label)

            copy_button = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
            copy_button.add_css_class("copy-amount-button")
            copy_button.set_tooltip_text("Копіювати суму")
            copy_button.set_sensitive(amount is not None)
            if amount is not None:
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

        append_amount_row("Розраховано програмою:", utility.calculated)
        append_amount_row("Нараховано компанією:", utility.billed)
        append_amount_row("Сплачено фактично:", utility.paid)
        
        # Buttons Box
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_margin_top(10)
        card.append(btn_box)
        
        # 1. Billed input button
        btn_bill = Gtk.Button(label="Нараховано")
        btn_bill.add_css_class("btn-secondary")
        btn_bill.connect("clicked", lambda x, p=period, s=service_key: self.on_enter_billed_clicked(p, s))
        btn_box.append(btn_bill)
        
        # 2. Pay Button (only if unpaid)
        if status == 0:
            btn_pay = Gtk.Button(label="Сплатити")
            btn_pay.add_css_class("btn-success")
            btn_pay.connect("clicked", lambda x, p=period, s=service_key: self.on_pay_clicked(p, s))
            btn_box.append(btn_pay)
            
            btn_skip = Gtk.Button(label="Аванс")
            btn_skip.add_css_class("btn-warning")
            btn_skip.connect("clicked", lambda x, p=period, s=service_key: self.on_skip_clicked(p, s))
            btn_box.append(btn_skip)
        else:
            # Edit payment button
            btn_edit_pay = Gtk.Button(label="Змінити оплату")
            btn_edit_pay.add_css_class("btn-secondary")
            btn_edit_pay.connect("clicked", lambda x, p=period, s=service_key: self.on_reset_payment_clicked(p, s))
            btn_box.append(btn_edit_pay)
            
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
            f"<b>Обрано до оплати: {total:.2f} грн</b>  ({count})"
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
        
        title = Gtk.Label(label="Історія платежів та показників")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        header_box.append(title)
        
        btn_export = Gtk.Button(label="Експорт")
        btn_export.add_css_class("btn-secondary")
        btn_export.set_valign(Gtk.Align.CENTER)
        btn_export.connect("clicked", self.on_export_clicked)
        header_box.append(btn_export)
        
        self.hist_box.append(header_box)
        
        periods = self.services.list_period_details()
        if not periods:
            no_data = Gtk.Label(label="Історія порожня.")
            self.hist_box.append(no_data)
            return

        for details in periods:
            period = details.period
            
            # Localize period name (Ukrainian months)
            period_name = self._format_period_name(period)
                
            tot_paid = details.paid_total

            # Main card container (vertical box for structured rows)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card.add_css_class("card")
            
            # 1. Top row: Period, Total Money Summary, and Buttons
            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            top_row.set_valign(Gtk.Align.CENTER)
            card.append(top_row)
            
            lbl_p = Gtk.Label(label=period_name)
            lbl_p.add_css_class("card-title")
            lbl_p.set_hexpand(True)
            lbl_p.set_halign(Gtk.Align.START)
            top_row.append(lbl_p)
            
            lbl_totals = Gtk.Label()
            lbl_totals.set_markup(f"<span size='medium'>Сплачено: <span foreground='#15803d'><b>{tot_paid:.2f} грн</b></span></span>")
            lbl_totals.set_margin_end(15)
            lbl_totals.set_valign(Gtk.Align.CENTER)
            top_row.append(lbl_totals)
            
            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            top_row.append(btn_box)
            
            btn_details = Gtk.Button(label="Детально")
            btn_details.add_css_class("btn-secondary")
            btn_details.connect("clicked", lambda x, p=period: self.show_details_view(p, origin="history"))
            btn_box.append(btn_details)
            
            btn_edit = Gtk.Button(label="Редагувати")
            btn_edit.add_css_class("btn-secondary")
            btn_edit.connect(
                "clicked", lambda x, p=period: self.show_readings_entry_dialog(p)
            )
            btn_box.append(btn_edit)
            
            btn_del = Gtk.Button(label="Видалити")
            btn_del.add_css_class("btn-danger")
            btn_del.connect("clicked", lambda x, p=period: self.on_delete_reading_clicked(p))
            btn_box.append(btn_del)
            
            # 2. Bottom row: Individual service paid details
            bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=15)
            bottom_row.set_margin_top(4)
            card.append(bottom_row)
            
            def add_service_summary(box, utility):
                lbl = Gtk.Label()
                lbl.set_halign(Gtk.Align.START)
                title = GLib.markup_escape_text(utility.title)
                if utility.payment_status is PaymentStatus.PAID:
                    lbl.set_markup(f"<span size='small' foreground='#15803d'><b>{title}:</b> {format_money(utility.paid)}</span>")
                elif utility.payment_status is PaymentStatus.PREPAID:
                    lbl.set_markup(f"<span size='small' foreground='#3b82f6'><b>{title}:</b> Аванс</span>")
                else:
                    lbl.set_markup(f"<span size='small' foreground='#ef4444'><b>{title}:</b> Не сплачено</span>")
                box.append(lbl)

            for utility in details.utilities:
                add_service_summary(bottom_row, utility)
            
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
        
        self.tariff_effective_period = datetime.now().strftime("%Y-%m")
        self.tariff_settings = self.services.tariff_settings(
            self.tariff_effective_period
        )
        
        # Grid of inputs
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(15)
        self.tariffs_box.append(grid)
        
        self.tariff_entries = {}
        
        for idx, setting in enumerate(self.tariff_settings):
            label_text = setting.title
            if setting.unit:
                label_text += f" ({setting.unit})"
            label_text += ":"
            lbl = Gtk.Label(label=label_text)
            lbl.set_halign(Gtk.Align.START)
            grid.attach(lbl, 0, idx, 1, 1)
            
            entry = Gtk.Entry()
            entry.set_text("" if setting.value is None else str(setting.value))
            grid.attach(entry, 1, idx, 1, 1)
            
            self.tariff_entries[setting] = entry
            
        btn_save = Gtk.Button(label="Зберегти тарифи")
        btn_save.add_css_class("btn-primary")
        btn_save.connect("clicked", self.on_save_tariffs_clicked)
        self.tariffs_box.append(btn_save)

    def on_save_tariffs_clicked(self, btn):
        try:
            changed = collect_tariff_setting_changes(
                (setting, entry.get_text())
                for setting, entry in self.tariff_entries.items()
            )
        except ValueError as error:
            self.show_error_dialog("Помилка", str(error))
            return
                
        if not changed:
            self.show_info_dialog("Інформація", "Тарифи не змінилися.")
            return
            
        # Check if we have unpaid readings to offer recalculation
        owners = {setting.owner for setting, _value in changed}
        if len(owners) != 1:
            self.show_error_dialog(
                "Збережіть окремо",
                "Зміни тарифів різних типів потрібно зберегти окремо.",
            )
            return
        rate_changes = [
            item for item in changed
            if item[0].kind is TariffSettingKind.RATE
        ]
        service_keys = {setting.service_key for setting, _value in rate_changes}
        if rate_changes and self.services.has_unpaid(service_keys):
            # Show recalculation prompt
            self.show_recalc_prompt_dialog(changed)
        else:
            # Just save
            try:
                self._save_tariff_changes(changed, recalculate_unpaid=False)
            except Exception as error:
                self.show_error_dialog("Помилка збереження", str(error))
                return
            self.show_info_dialog("Успішно", "Тарифи збережено!")
            self.refresh_tariffs()

    def show_recalc_prompt_dialog(self, changed_tariffs):
        dialog = ModalWindow(title="Зміна тарифів", transient_for=self.win, modal=True)
        dialog.set_default_size(420, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        content.append(box)
        
        lbl = Gtk.Label(label="Ви змінили тарифи. Бажаєте перерахувати суми до сплати для неоплачених періодів за новими тарифами?")
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_yes = Gtk.Button(label="Так, перерахувати")
        btn_yes.add_css_class("btn-success")
        
        btn_no = Gtk.Button(label="Ні, тільки зберегти")
        btn_no.add_css_class("btn-secondary")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_yes)
        btn_box.append(btn_no)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def do_yes(btn):
            try:
                self._save_tariff_changes(changed_tariffs, recalculate_unpaid=True)
            except Exception as error:
                self.show_error_dialog("Помилка збереження", str(error))
                return
            self.show_info_dialog("Успішно", "Тарифи збережено та неоплачені рахунки перераховано!")
            dialog.destroy()
            self.refresh_tariffs()
            
        def do_no(btn):
            try:
                self._save_tariff_changes(changed_tariffs, recalculate_unpaid=False)
            except Exception as error:
                self.show_error_dialog("Помилка збереження", str(error))
                return
            self.show_info_dialog("Успішно", "Тарифи збережено без перерахунку.")
            dialog.destroy()
            self.refresh_tariffs()
            
        btn_yes.connect("clicked", do_yes)
        btn_no.connect("clicked", do_no)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def _save_tariff_changes(self, changed, recalculate_unpaid):
        self.services.save_tariff_changes(
            changed, self.tariff_effective_period, recalculate_unpaid,
        )

    # ==========================================
    # ACTION DIALOGS & HANDLERS
    # ==========================================
    def on_register_readings_clicked(self, btn):
        self.show_readings_entry_dialog(None)

    def on_edit_reading_clicked(self, period):
        self.show_readings_entry_dialog(period)

    def show_readings_entry_dialog(self, period=None):
        title_text = "Редагування показників" if period else "Зареєструвати показники"
        dialog = ModalWindow(title=title_text, transient_for=self.win, modal=True)
        dialog.set_default_size(450, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        content.append(box)
        
        # Period selection
        p_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        p_lbl = Gtk.Label(label="Період (РРРР-ММ):")
        p_entry = Gtk.Entry()
        if period:
            p_entry.set_text(period)
            p_entry.set_sensitive(False) # Cannot edit period of existing
        else:
            p_entry.set_text(self._previous_month_period())
            p_entry.set_sensitive(False)
        p_box.append(p_lbl)
        p_box.append(p_entry)
        box.append(p_box)
        
        editor = self.services.edit_period(p_entry.get_text())

        entries = {}
        def add_row(service_key, field_kind, field, initial):
            r_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            unit = f" ({field.unit})" if field.unit else ""
            lbl = Gtk.Label(label=f"{field.title}{unit}:")
            lbl.set_hexpand(True)
            lbl.set_halign(Gtk.Align.START)
            ent = Gtk.Entry()
            ent.set_sensitive(field.editable)
            if initial is not None:
                ent.set_text(str(initial))
            r_box.append(lbl)
            r_box.append(ent)
            box.append(r_box)
            entries[(service_key, field_kind, field.key)] = ent

        for utility in editor.utilities:
            if utility.billing_mode is BillingMode.BILLED_ONLY:
                continue
            if period and not utility.exists_in_period:
                continue
            if not (utility.readings or utility.quantities):
                continue
            heading = Gtk.Label(label=utility.title)
            heading.set_halign(Gtk.Align.START)
            heading.add_css_class("heading")
            box.append(heading)
            for field in utility.readings:
                add_row(utility.service_key, "reading", field, field.value)
            for field in utility.quantities:
                add_row(
                    utility.service_key, "quantity", field,
                    field.value if field.value is not None else field.default,
                )
        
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
        
        def do_save(btn):
            p_text = p_entry.get_text().strip()
            if not p_text:
                self.show_error_dialog("Помилка", "Період не може бути порожнім!")
                return
                
            try:
                projection = self.services.edit_period(p_text)
                utilities = []
                for utility in projection.utilities:
                    if utility.billing_mode is BillingMode.BILLED_ONLY:
                        continue
                    if period and not utility.exists_in_period:
                        continue
                    readings = tuple(NamedValue(
                        field.key, _entry_decimal(entries, utility.service_key, "reading", field.key)
                    ) for field in utility.readings if field.editable)
                    quantities = tuple(NamedValue(
                        field.key, _entry_decimal(entries, utility.service_key, "quantity", field.key)
                    ) for field in utility.quantities)
                    utilities.append(UtilityPeriodInput(
                        utility.service_key, readings, quantities
                    ))
                if period:
                    self.services.amend_period_inputs(p_text, tuple(utilities))
                else:
                    self.services.save_period(p_text, tuple(utilities))
                
                self.refresh_dashboard()
                self.refresh_history()
                dialog.destroy()
            except IncompleteMeterReadingsError as error:
                self.show_error_dialog("Неповні показники", str(error))
            except (PeriodCalculationError, ValueError) as error:
                self.show_error_dialog("Помилка", str(error))
                
        btn_save.connect("clicked", do_save)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def on_delete_reading_clicked(self, period):
        dialog = ModalWindow(title="Видалення", transient_for=self.win, modal=True)
        dialog.set_default_size(380, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(
            label=(f"Видалити весь період {period}? Будуть видалені всі "
                   "послуги цього періоду, включно з custom-послугами.")
        )
        lbl.set_wrap(True)
        lbl.set_halign(Gtk.Align.START)
        box.append(lbl)
        
        # Left-aligned button container
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        
        btn_del = Gtk.Button(label="Видалити")
        btn_del.add_css_class("btn-warning")
        
        btn_cancel = Gtk.Button(label="Скасувати")
        btn_cancel.add_css_class("btn-secondary")
        
        btn_box.append(btn_del)
        btn_box.append(btn_cancel)
        box.append(btn_box)
        
        def do_delete(btn):
            try:
                self.services.delete_period(period)
            except ValueError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.refresh_dashboard()
            self.refresh_history()
            dialog.destroy()
            
        btn_del.connect("clicked", do_delete)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def on_enter_billed_clicked(self, period, service):
        dialog = ModalWindow(title="Внесення нарахування", transient_for=self.win, modal=True)
        dialog.set_default_size(350, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl = Gtk.Label(label=f"Введіть суму, нараховану компанією:")
        box.append(lbl)
        
        entry = Gtk.Entry()
        # Prepopulate existing
        details = self.services.utility_details(period, service)
        if not details:
            return
        existing_val = details.billed
        if existing_val is not None:
            entry.set_text(str(existing_val))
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
        
        def do_save(btn):
            try:
                val = parse_decimal_amount(entry.get_text())
                self.services.update_charges(
                    period, billed_updates=(BilledUpdate(service, val),)
                )
                self.refresh_dashboard()
                dialog.destroy()
            except ValueError:
                self.show_error_dialog("Помилка", "Будь ласка, введіть числове значення!")
                
        btn_save.connect("clicked", do_save)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def on_pay_clicked(self, period, service):
        details = self.services.utility_details(period, service)
        if not details:
            return

        options = self.services.payment_options(period, service)
        calc_val = options.calculated
        billed_val = options.billed
        
        dialog = ModalWindow(title="Сплатити", transient_for=self.win, modal=True)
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
        calc_label = (
            f"Розрахована програмою: {calc_val:.2f} грн"
            if calc_val is not None else "Розрахована програмою: -- грн"
        )
        rad_calc = Gtk.CheckButton(label=calc_label)
        rad_calc.set_sensitive(calc_val is not None)
        rad_calc.set_active(calc_val is not None)
        box.append(rad_calc)
        
        rad_billed = Gtk.CheckButton(label="Нарахована компанією: -- грн")
        rad_billed.set_group(rad_calc)
        if billed_val is not None:
            rad_billed.set_label(f"Нарахована компанією: {billed_val:.2f} грн")
            if calc_val is None:
                rad_billed.set_active(True)
        else:
            rad_billed.set_sensitive(False)
        box.append(rad_billed)
        
        rad_custom = Gtk.CheckButton(label="Інша сума (ввести вручну):")
        rad_custom.set_group(rad_calc)
        box.append(rad_custom)
        
        custom_entry = Gtk.Entry()
        custom_entry.set_placeholder_text("Введіть суму...")
        custom_entry.set_sensitive(False)
        box.append(custom_entry)
        
        # Enable entry only when custom is selected
        def on_rad_toggled(btn):
            custom_entry.set_sensitive(rad_custom.get_active())
        rad_custom.connect("toggled", on_rad_toggled)
        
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
        
        def do_submit(btn):
            choice = PaymentAmountChoice.CALCULATED
            custom_val = None
            
            if rad_billed.get_active():
                choice = PaymentAmountChoice.BILLED
            elif rad_custom.get_active():
                choice = PaymentAmountChoice.CUSTOM
                try:
                    custom_val = parse_decimal_amount(custom_entry.get_text())
                except ValueError:
                    self.show_error_dialog("Помилка", "Будь ласка, введіть числове значення суми!")
                    return
                    
            try:
                self.services.pay(period, service, choice, custom_val)
            except ValueError as error:
                self.show_error_dialog("Помилка", str(error))
                return
            self.refresh_dashboard()
            dialog.destroy()
            
        btn_submit.connect("clicked", do_submit)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def on_skip_clicked(self, period, service):
        self.services.record_payment(
            period, service, Decimal("0"), PaymentStatus.PREPAID,
        )
        self.show_info_dialog("Успішно", "Позначено як Аванс / Пропущено. Ця послуга більше не вважатиметься боргом за цей місяць.")
        self.refresh_dashboard()

    def on_reset_payment_clicked(self, period, service):
        self.services.record_payment(
            period, service, Decimal("0"), PaymentStatus.UNPAID,
        )
        self.refresh_dashboard()

    def show_report_modal(self, period):
        details = self.services.period_details(period)
        if not details:
            return
        
        dialog = ModalWindow(title="Звіт для месенджерів", transient_for=self.win, modal=True)
        dialog.set_default_size(550, 690)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        content.append(box)
        
        title = Gtk.Label(label="Передача показників в один клік")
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
            
            btn_copy = Gtk.Button(label="Копіювати")
            btn_copy.add_css_class("btn-secondary")
            btn_copy.set_valign(Gtk.Align.CENTER)
            
            def do_copy(btn):
                clipboard = self.win.get_clipboard()
                clipboard.set(str(copy_data))
                # Micro-animation
                btn.set_label("Скопіювано! ✓")
                GLib.timeout_add(1500, lambda: btn.set_label("Копіювати") or False)
                
            btn_copy.connect("clicked", do_copy)
            h_box.append(btn_copy)
            
            card_box.append(item_box)

        for report_card in build_quick_report(details):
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
        
        accounts = self.services.accounts()
        
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(15)
        self.accounts_box.append(grid)
        
        self.account_entries = {}
        
        for idx, account in enumerate(accounts):
            lbl = Gtk.Label(label=f"{account.title} (Особовий рахунок):")
            lbl.set_halign(Gtk.Align.START)
            grid.attach(lbl, 0, idx, 1, 1)
            
            entry = Gtk.Entry()
            entry.set_text(account.account_number)
            entry.set_hexpand(True) # Automatically expand to the full width
            grid.attach(entry, 1, idx, 1, 1)
            
            self.account_entries[account.key] = entry
            
        btn_save = Gtk.Button(label="Зберегти рахунки")
        btn_save.add_css_class("btn-primary")
        btn_save.connect("clicked", self.on_save_accounts_clicked)
        self.accounts_box.append(btn_save)

    def on_save_accounts_clicked(self, btn):
        self.services.save_accounts({
            key: entry.get_text() for key, entry in self.account_entries.items()
        })
            
        self.show_info_dialog("Успішно", "Особові рахунки збережено!")
        self.refresh_accounts()
        self.refresh_dashboard()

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

        details = self.services.period_details(period)
        if details is None:
            self.show_error_dialog(
                "Помилка", f"Не знайдено даних для періоду {period}!"
            )
            self.switch_tab(origin)
            return

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=15)
        header_box.add_css_class("details-header-box")
        btn_back = Gtk.Button(label="← Назад")
        btn_back.add_css_class("btn-secondary")
        btn_back.connect("clicked", lambda _button: self.switch_tab(self.details_origin))
        header_box.append(btn_back)

        lbl_title = Gtk.Label(
            label=f"Деталі рахунків: {self._format_period_name(period)}"
        )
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

        def money_text(value):
            return "—" if value is None else f"{value:.2f} грн"

        def decimal_text(value):
            if value is None:
                return "—"
            return format(value.normalize(), "f")

        def readings_text(utility):
            if not utility.readings:
                return "—"
            return "\n".join(
                f"{reading.title}: {decimal_text(reading.value)} {reading.unit}".rstrip()
                for reading in utility.readings
            )

        def rates_text(utility):
            if utility.calculation_details is CalculationDetailsStatus.NOT_APPLICABLE:
                return "За рахунком"
            if utility.calculation_details is CalculationDetailsStatus.UNAVAILABLE_LEGACY:
                return "Історична деталізація недоступна"
            return "\n".join(
                f"{line.title}: {decimal_text(line.rate)}"
                + (f" грн/{line.unit}" if line.unit else " грн")
                for line in utility.lines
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

        summary_grid = Gtk.Grid()
        summary_grid.add_css_class("details-grid")
        summary_grid.set_row_spacing(2)
        summary_grid.set_column_spacing(2)
        summary.append(summary_grid)

        headers = (
            "Послуга", "Показники", "Тарифні позиції",
            "Розраховано", "Нараховано", "Сплачено", "Статус",
        )
        for column, title in enumerate(headers):
            summary_grid.attach(make_cell(title, is_header=True), column, 0, 1, 1)

        for row, utility in enumerate(details.utilities, start=1):
            values = (
                utility.title,
                readings_text(utility),
                rates_text(utility),
                money_text(utility.calculated),
                money_text(utility.billed),
                money_text(utility.paid),
                STATUS_LABELS.get(int(utility.payment_status), STATUS_LABELS[0]),
            )
            for column, value in enumerate(values):
                summary_grid.attach(make_cell(value), column, row, 1, 1)

        total_row = len(details.utilities) + 1
        total_values = (
            "РАЗОМ", "", "",
            money_text(details.calculated_total),
            money_text(details.billed_total),
            money_text(details.paid_total),
            "",
        )
        for column, value in enumerate(total_values):
            summary_grid.attach(make_cell(value, is_bold=True), column, total_row, 1, 1)

        notebook.append_page(summary, Gtk.Label(label="Зведена"))

        for utility in details.utilities:
            tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            tab.set_margin_start(10)
            tab.set_margin_end(10)
            tab.set_margin_top(15)
            tab.set_margin_bottom(10)

            title = Gtk.Label(label=utility.title)
            title.add_css_class("details-tab-title")
            title.set_halign(Gtk.Align.START)
            tab.append(title)

            if utility.account_number:
                account = Gtk.Label(
                    label=f"Особовий рахунок: {utility.account_number}"
                )
                account.add_css_class("value-label")
                account.set_halign(Gtk.Align.START)
                tab.append(account)

            if utility.readings:
                reading_grid = Gtk.Grid()
                reading_grid.add_css_class("details-grid")
                reading_grid.set_row_spacing(2)
                reading_grid.set_column_spacing(2)
                tab.append(reading_grid)
                for column, heading in enumerate(
                    ("Показник", "Поточний", "Попередній", "Різниця")
                ):
                    reading_grid.attach(
                        make_cell(heading, is_header=True), column, 0, 1, 1
                    )
                for row, reading in enumerate(utility.readings, start=1):
                    unit = f" {reading.unit}" if reading.unit else ""
                    reading_grid.attach(make_cell(reading.title), 0, row, 1, 1)
                    reading_grid.attach(
                        make_cell(f"{decimal_text(reading.value)}{unit}"),
                        1, row, 1, 1,
                    )
                    previous = (
                        "—" if reading.previous is None
                        else f"{decimal_text(reading.previous)}{unit}"
                    )
                    reading_grid.attach(make_cell(previous), 2, row, 1, 1)
                    difference = (
                        "—" if reading.previous is None
                        else f"{decimal_text(reading.value - reading.previous)}{unit}"
                    )
                    reading_grid.attach(make_cell(difference), 3, row, 1, 1)

            if utility.calculation_details is CalculationDetailsStatus.SNAPSHOT:
                line_grid = Gtk.Grid()
                line_grid.add_css_class("details-grid")
                line_grid.set_row_spacing(2)
                line_grid.set_column_spacing(2)
                tab.append(line_grid)
                for column, heading in enumerate(
                    ("Складова", "Кількість / споживання", "Тариф", "Сума")
                ):
                    line_grid.attach(
                        make_cell(heading, is_header=True), column, 0, 1, 1
                    )
                for row, line in enumerate(utility.lines, start=1):
                    quantity = decimal_text(line.quantity)
                    if line.quantity is not None and line.unit:
                        quantity += f" {line.unit}"
                    rate = f"{decimal_text(line.rate)} грн"
                    if line.unit:
                        rate += f"/{line.unit}"
                    for column, value in enumerate(
                        (line.title, quantity, rate, money_text(line.amount))
                    ):
                        line_grid.attach(make_cell(value), column, row, 1, 1)
            else:
                message = (
                    "Сума вводиться з рахунку; програмний розрахунок не виконується."
                    if utility.calculation_details
                    is CalculationDetailsStatus.NOT_APPLICABLE
                    else "Історична деталізація цього розрахунку не зберігалася."
                )
                info = Gtk.Label(label=message)
                info.set_halign(Gtk.Align.START)
                info.set_wrap(True)
                info.add_css_class("value-label")
                tab.append(info)

            totals_grid = Gtk.Grid()
            totals_grid.add_css_class("details-grid")
            totals_grid.set_row_spacing(2)
            totals_grid.set_column_spacing(2)
            tab.append(totals_grid)
            totals = (
                ("Розраховано", money_text(utility.calculated)),
                ("Нараховано", money_text(utility.billed)),
                ("Сплачено", money_text(utility.paid)),
                (
                    "Статус",
                    STATUS_LABELS.get(
                        int(utility.payment_status), STATUS_LABELS[0]
                    ),
                ),
                ("Дата оплати", utility.paid_date or "—"),
            )
            for row, (label, value) in enumerate(totals):
                totals_grid.attach(make_cell(label, is_bold=True), 0, row, 1, 1)
                totals_grid.attach(make_cell(value), 1, row, 1, 1)

            notebook.append_page(tab, Gtk.Label(label=utility.title))
    def on_export_clicked(self, btn):
        available_periods = self.services.list_periods()
        if not available_periods:
            self.show_error_dialog("Помилка", "Немає записів для експорту!")
            return
            
        periods = sorted(available_periods)
        
        dialog = ModalWindow(title="Налаштування експорту", transient_for=self.win, modal=True)
        dialog.set_default_size(350, -1)
        
        content = dialog.get_content_area()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_top(15)
        box.set_margin_bottom(15)
        content.append(box)
        
        lbl_msg = Gtk.Label(label="Виберіть діапазон періодів для експорту:")
        lbl_msg.set_halign(Gtk.Align.START)
        box.append(lbl_msg)
        
        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(10)
        box.append(grid)
        
        lbl_start = Gtk.Label(label="Початковий місяць:")
        lbl_start.set_halign(Gtk.Align.START)
        grid.attach(lbl_start, 0, 0, 1, 1)
        
        combo_start = create_string_dropdown(periods)
        grid.attach(combo_start, 1, 0, 1, 1)
        
        lbl_end = Gtk.Label(label="Кінцевий місяць:")
        lbl_end.set_halign(Gtk.Align.START)
        grid.attach(lbl_end, 0, 1, 1, 1)
        
        combo_end = create_string_dropdown(periods)
        grid.attach(combo_end, 1, 1, 1, 1)
        
        # Set defaults: last 12 months range
        default_start_idx = max(0, len(periods) - 12)
        default_end_idx = len(periods) - 1
        combo_start.set_selected(default_start_idx)
        combo_end.set_selected(default_end_idx)
        
        lbl_format = Gtk.Label(
            label="Формат файлу: універсальний Excel v2 (.xlsx)"
        )
        lbl_format.set_halign(Gtk.Align.START)
        lbl_format.add_css_class("value-label")
        box.append(lbl_format)
        
        # Action buttons
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_halign(Gtk.Align.START)
        btn_box.set_margin_top(4)
        box.append(btn_box)
        
        btn_export = Gtk.Button(label="Експортувати")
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
            
            if not start_p or not end_p:
                return
            if start_p > end_p:
                self.show_error_dialog("Помилка", "Початковий місяць не може бути пізнішим за кінцевий!")
                return
                
            dialog.destroy()
            self.run_export_file_chooser(start_p, end_p)
            
        btn_export.connect("clicked", do_export)
        btn_cancel.connect("clicked", lambda x: dialog.destroy())
        
        dialog.present()

    def run_export_file_chooser(self, start_period, end_period):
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
        default_name = f"Комуналка_експорт_{start_period}_to_{end_period}.xlsx"
        file_dialog.set_initial_name(default_name)

        def on_save_done(dialog, result):
            try:
                gfile = dialog.save_finish(result)
                if gfile:
                    file_path = gfile.get_path()
                    if not file_path.lower().endswith(".xlsx"):
                        file_path += ".xlsx"
                    self.export_to_excel(start_period, end_period, file_path)
            except GLib.Error:
                pass  # User cancelled

        file_dialog.save(self.win, None, on_save_done)


    def export_to_excel(self, start_period, end_period, filepath):
        try:
            workbook = self.services.export_workbook(start_period, end_period)
            if workbook is None:
                self.show_error_dialog("Помилка", "Не знайдено даних у вибраному діапазоні!")
                return
            workbook.save(filepath)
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
