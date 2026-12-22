"""Assemble the GTK sidebar and stack and bind their callbacks."""
import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Gtk, Pango

from application.desktop.household_workflow import kyiv_clock
from gtk_ui.appearance import GtkAppearanceSettings, load_scaled_texture
from gtk_ui.backup_settings import GtkBackupSettings
from gtk_ui.dashboard import GtkDashboard
from gtk_ui.details import GtkDetails
from gtk_ui.form_style import FormPage
from gtk_ui.history import GtkHistory
from gtk_ui.households.accounts import GtkHouseholdAccounts
from gtk_ui.households.management import GtkHouseholdManagement
from gtk_ui.households.meters import GtkHouseholdMeters
from gtk_ui.households.services import GtkHouseholdServices
from gtk_ui.households.workspace import GtkHouseholdShell
from gtk_ui.service_catalogue import GtkCatalogue
from gtk_ui.sidebar_icons import sidebar_image
from paths import project_path


def build_shell(shell, appearance, *, catalogue_only):
    # Main layout: Sidebar + Content Stack
    main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    shell.win.set_child(main_box)

    # Sidebar
    sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
    sidebar_box.add_css_class("sidebar")
    sidebar_box.set_size_request(224, -1)
    main_box.append(sidebar_box)

    sidebar_box.append(_sidebar_brand())

    # Helper to create sidebar button with symbolic icon
    def create_sidebar_btn(route, text_label):
        btn = Gtk.Button()
        btn.add_css_class("sidebar-button")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_halign(Gtk.Align.START)

        box.append(sidebar_image(route))

        lbl = Gtk.Label(label=text_label)
        box.append(lbl)

        btn.set_child(box)
        return btn

    # Sidebar Navigation Buttons
    shell.btn_dash = create_sidebar_btn("dashboard", "Панель")
    shell.btn_dash.connect("clicked", lambda x: shell.switch_tab("dashboard"))
    sidebar_box.append(shell.btn_dash)

    shell.btn_hist = create_sidebar_btn("history", "Історія")
    shell.btn_hist.connect("clicked", lambda x: shell.switch_tab("history"))
    sidebar_box.append(shell.btn_hist)

    shell.btn_meters = create_sidebar_btn("meters", "Лічильники")
    shell.btn_meters.connect("clicked", lambda _button: shell.switch_tab("meters"))
    sidebar_box.append(shell.btn_meters)

    shell.btn_services = create_sidebar_btn("services", "Послуги оселі")
    shell.btn_services.connect("clicked", lambda _button: shell.switch_tab("services"))
    sidebar_box.append(shell.btn_services)
    shell.btn_catalogue = create_sidebar_btn("tariffs", "Послуги й тарифи")
    shell.btn_catalogue.connect("clicked", lambda _button: shell.switch_tab("catalogue"))
    sidebar_box.append(shell.btn_catalogue)
    shell.btn_settings = create_sidebar_btn("settings", "Налаштування")
    shell.btn_settings.connect("clicked", lambda _button: shell.switch_tab("settings"))
    sidebar_box.append(shell.btn_settings)

    shell.household_shell = GtkHouseholdShell(
        shell.workflows, shell._workspace_changed,
        open_management=lambda: shell.switch_tab("household-management"),
        open_create=shell._open_household_creation,
    )
    sidebar_box.append(shell.household_shell.widget)

    spacer = Gtk.Box()
    spacer.set_vexpand(True)
    sidebar_box.append(spacer)

    shell.btn_guide = create_sidebar_btn("getting-started", "Початок роботи")
    shell.btn_guide.connect("clicked", lambda _button: shell.switch_tab("getting-started"))
    sidebar_box.append(shell.btn_guide)

    # Action button at the bottom of the sidebar
    btn_add = shell.btn_readings = Gtk.Button()
    btn_add.add_css_class("btn-primary")
    btn_add.set_margin_bottom(16)
    btn_add.set_margin_start(8)
    btn_add.set_margin_end(8)
    btn_add.connect("clicked", shell.on_register_readings_clicked)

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

    shell.log_banner = _build_log_banner(shell)
    content_box.append(shell.log_banner)

    # Content Stack
    shell.stack = Gtk.Stack()
    shell.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    shell.stack.set_transition_duration(250)
    shell.stack.set_hexpand(True)
    shell.stack.set_vexpand(True)
    content_box.append(shell.stack)

    # Build views
    _build_dashboard_view(shell)
    _build_history_view(shell)
    _build_accounts_view(shell)
    shell.meters = GtkHouseholdMeters(shell.workflows, shell._household_changed,
                              open_final_period=shell._open_meter_final_period)
    shell.stack.add_named(shell.meters.widget, "meters")
    _build_details_view(shell)
    shell.services = GtkHouseholdServices(shell.workflows, shell._household_changed,
                                         open_account=shell.open_service_account)
    shell.stack.add_named(shell.services.widget, "services")
    shell.catalogue = GtkCatalogue(
        shell.workflows, today=lambda: kyiv_clock().date(), on_cutoff_changed=shell._provider_cutoff_changed,
        allow_older_provider_actions=not catalogue_only,
        shared_plans_allowed=lambda: not catalogue_only and shell._workspace_actions_allowed(),
        on_shared_plan_changed=shell._household_changed,
    )
    shell.stack.add_named(shell.catalogue.widget, "catalogue")
    settings = FormPage("Налаштування")
    GtkAppearanceSettings(appearance, shell.win.get_display(), settings)
    shell.backup_settings = GtkBackupSettings(shell, settings)
    shell.stack.add_named(settings.widget, "settings")
    shell.household_management = GtkHouseholdManagement(
        shell.workflows, shell._refresh_household_selector, open_final_period=shell._open_archive_final_period,
    )
    shell.stack.add_named(shell.household_management.widget, "household-management")


def _sidebar_brand():
    logo_width = 168
    brand = Gtk.Stack()
    holder = Adw.Clamp(child=brand, maximum_size=logo_width, tightening_threshold=logo_width)
    holder.set_margin_top(9)
    holder.set_margin_bottom(22)
    fallback = Gtk.Label(label="UtilityTracker")
    fallback.add_css_class("title")
    picture = Gtk.Picture()
    picture.set_alternative_text("UtilityTracker")
    picture.set_can_shrink(False)
    brand.add_child(fallback)
    brand.add_child(picture)

    manager = None
    theme_handler = None

    def update(style, *_args):
        name = "logo-dark.svg" if style.get_dark() else "logo-light.svg"
        try:
            texture = load_scaled_texture(project_path("assets", name), logo_width, -1)
        except GLib.Error:
            picture.set_paintable(None)
            brand.set_visible_child(fallback)
        else:
            picture.set_paintable(texture)
            brand.set_visible_child(picture)

    def mapped(widget):
        nonlocal manager, theme_handler
        manager = Adw.StyleManager.get_for_display(widget.get_display())
        update(manager)
        theme_handler = manager.connect("notify::dark", update)

    def unmapped(_widget):
        nonlocal manager, theme_handler
        if manager is not None:
            manager.disconnect(theme_handler)
            manager = theme_handler = None

    brand.connect("map", mapped)
    brand.connect("unmap", unmapped)
    return holder


def _build_dashboard_view(shell):
    shell.dashboard = GtkDashboard(shell.workflows, shell)
    dashboard_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    shell.dashboard_warning = Gtk.Label(
        label="Осель не знайдено. Додайте оселю, щоб почати.",
        wrap=True,
        xalign=0,
    )
    shell.dashboard_warning.add_css_class("reminder-banner")
    shell.dashboard_warning.set_margin_top(24)
    shell.dashboard_warning.set_margin_start(24)
    shell.dashboard_warning.set_margin_end(24)
    dashboard_page.append(shell.dashboard_warning)
    dashboard_page.append(shell.dashboard.widget)
    shell.dashboard.widget.set_vexpand(True)
    shell.stack.add_named(dashboard_page, "dashboard")
    shell.guide = GtkDashboard(shell.workflows, shell)
    shell.stack.add_named(shell.guide.widget, "getting-started")


def _build_history_view(shell):
    shell.history = GtkHistory(shell.workflows, shell)
    shell.stack.add_named(shell.history.widget, "history")


def _build_accounts_view(shell):
    shell.accounts = GtkHouseholdAccounts(shell.workflows, shell._household_changed, shell.close_service_account)
    shell.stack.add_named(shell.accounts.widget, "service-account")


def _build_details_view(shell):
    shell.details = GtkDetails(shell)
    shell.stack.add_named(shell.details.widget, "details")


def _build_log_banner(shell):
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

    shell.log_banner_label = Gtk.Label()
    shell.log_banner_label.set_hexpand(True)
    shell.log_banner_label.set_halign(Gtk.Align.START)
    shell.log_banner_label.set_valign(Gtk.Align.CENTER)
    shell.log_banner_label.set_single_line_mode(True)
    shell.log_banner_label.set_lines(1)
    shell.log_banner_label.set_ellipsize(Pango.EllipsizeMode.END)
    banner.append(shell.log_banner_label)

    btn_open = Gtk.Button(label="Відкрити лог")
    btn_open.add_css_class("btn-secondary")
    btn_open.set_valign(Gtk.Align.CENTER)
    btn_open.connect("clicked", shell.on_open_log_clicked)
    banner.append(btn_open)

    btn_hide = Gtk.Button(label="Сховати")
    btn_hide.add_css_class("btn-secondary")
    btn_hide.set_valign(Gtk.Align.CENTER)
    btn_hide.connect("clicked", shell.on_hide_log_banner_clicked)
    banner.append(btn_hide)

    return banner
