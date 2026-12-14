"""GTK application and window lifecycle."""
import logging
import os
import sys
from tempfile import NamedTemporaryFile

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

from app_logging import APP_LOGGER_NAME
from application.desktop.household_workflow import kyiv_clock
from application.onboarding import OnboardingError
from composition import DesktopApplication, build_desktop_application
from composition.gtk_startup import GtkStartupCoordinator
from database_safety import DatabaseWriterLockError
from gtk_ui.appearance import AppearancePreference
from gtk_ui.form_style import FormPage, action
from gtk_ui.navigation import GtkShellNavigation
from gtk_ui.shell import build_shell
from gtk_ui.styles import install_application_styles
from paths import (
    APP_ID,
    installed_linux_icon_path,
    light_icon_path,
    linux_icon_dir,
    project_path,
    resolve_linux_icon,
)

LOGGER = logging.getLogger(APP_LOGGER_NAME)


class UtilityTrackerApp(Gtk.Application, GtkShellNavigation):
    def __init__(self, desktop=None, database=None, writer_lock=None, standalone=False):
        super().__init__(application_id=APP_ID,
                         flags=(Gio.ApplicationFlags.NON_UNIQUE if standalone
                                else Gio.ApplicationFlags.FLAGS_NONE))
        self._launcher_icon = None
        if sys.platform == "linux":
            self.add_main_option(
                "icon", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                "Use the icon supplied by the desktop launcher", "PATH",
            )
        self._appearance = AppearancePreference()
        self._writer_lock = writer_lock
        self._startup = None if desktop is not None else GtkStartupCoordinator(
            database, self._build_desktop,
            before_build=self._promote_writer_lock,
        )
        self._defer_onboarding = self._startup is not None and self._startup.needs_onboarding
        desktop = None if self._defer_onboarding else (desktop or self._startup.desktop())
        self._catalogue_only = not self._defer_onboarding and GtkStartupCoordinator.catalogue_origin(database)
        if desktop is not None and not isinstance(desktop, DesktopApplication):
            raise TypeError("desktop must be a DesktopApplication")
        self.workflows = desktop.workflows if desktop is not None else None
        self._initialize_shell_navigation()

    def do_handle_local_options(self, options):
        icon = options.lookup_value("icon", None)
        self._launcher_icon = icon.get_string() if icon is not None else None
        return -1

    def install_system_icon(self):
        target = installed_linux_icon_path()
        if os.path.lexists(target):
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent) as temporary:
                temporary.write(light_icon_path().read_bytes())
                temporary.flush()
                os.fchmod(temporary.fileno(), 0o644)
                # Publish a complete file only if the installer has not won the race.
                os.link(temporary.name, target)
        except FileExistsError:
            pass
        except OSError:
            LOGGER.warning("Could not install system icon", exc_info=True)

    def _set_linux_window_icon(self, window):
        native = window.get_surface()
        selected = resolve_linux_icon(self._launcher_icon)
        fallback = light_icon_path()
        candidates = (selected,) if selected == fallback else (selected, fallback)
        for path in candidates:
            try:
                textures = [
                    Gdk.Texture.new_for_pixbuf(
                        GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True),
                    )
                    for size in (32, 64, 128)
                ]
            except GLib.Error:
                continue
            native.set_icon_list(textures)
            return
        LOGGER.warning("Could not load window icon")

    def do_activate(self):
        self.win = Gtk.ApplicationWindow(application=self)
        self.win.set_title("UtilityTracker")
        self.win.set_default_size(1200, 800)
        self.win.set_size_request(1024, 700)

        if sys.platform == "linux":
            if self._launcher_icon is None:
                self.install_system_icon()
            self.win.connect_after("realize", self._set_linux_window_icon)
        else:
            try:
                icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
                icon_theme.add_search_path(project_path())
                icon_theme.add_search_path(str(linux_icon_dir()))
                self.win.set_icon_name("icon" if not icon_theme.has_icon(APP_ID)
                                       and icon_theme.has_icon("icon") else APP_ID)
            except Exception:
                LOGGER.warning("Could not set window icon", exc_info=True)

        display = self.win.get_display()
        self._appearance.apply(display)
        install_application_styles(display)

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

    def build_ui(self):
        build_shell(self, self._appearance, catalogue_only=self._catalogue_only)
        self._start_shell_navigation()
