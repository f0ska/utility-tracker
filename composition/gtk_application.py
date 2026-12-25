"""GTK application and window lifecycle."""
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from tempfile import NamedTemporaryFile
from threading import Event

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from adapters.settings import SettingsStore
from app_logging import APP_LOGGER_NAME
from application.backups import BackupError
from application.desktop.household_workflow import kyiv_clock
from application.onboarding import OnboardingError
from composition import DesktopApplication, build_desktop_application
from composition.drive_session import DriveSession
from composition.gtk_startup import GtkStartupCoordinator
from database_safety import DatabaseWriterLockError
from gtk_ui.appearance import AppearancePreference, load_scaled_texture
from gtk_ui.controls import KeyDropDown
from gtk_ui.form_style import FormPage, action, choice_row, feedback, present_feedback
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


class _WorkspaceWindow(GtkShellNavigation):
    def __init__(self, application, window):
        self._application = application
        self.win = window
        self._closed = False
        self._initialize_shell_navigation()

    @property
    def workflows(self):
        return self._application.workflows

    @property
    def backup_workflow(self):
        return self._application.backup_workflow

    @property
    def backup_unavailable_reason(self):
        return self._application.backup_unavailable_reason

    @property
    def backup_startup_error(self):
        return self._application.backup_startup_error

    @property
    def drive(self):
        return self._application.drive

    def download_drive_copy(self, copy, completed):
        self.drive.download(copy, completed, wanted=lambda: not self._closed)

    def submit_backup(self, operation, completed, failed, *, inventory_changed=True):
        self._application.submit_backup(
            operation, completed, failed, inventory_changed=inventory_changed, origin=self,
        )

    def restart_with_backup(self, candidate):
        self._application.restart_with_backup(candidate)

    def refresh_log_banner(self):
        if self.win is None or self._closed:
            return GLib.SOURCE_REMOVE
        return super().refresh_log_banner()


class _DriveBackups:
    """Give Drive operations the application's backup executor."""

    def __init__(self, application, executor):
        self._application = application
        self._executor = executor

    def wait(self, operation):
        workflow = self._application.backup_workflow
        return self._executor.submit(operation, workflow).result()

    def submit(self, operation, completed, failed):
        workflow = self._application.backup_workflow
        self._application.submit_backup(
            lambda: operation(workflow), completed, failed, inventory_changed=False,
        )


def _post_to_main_loop(callback):
    def call():
        callback()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(call)


class UtilityTrackerApp(Gtk.Application):
    copy_retained_amount = GtkShellNavigation.copy_retained_amount

    def __init__(
        self, desktop=None, database=None, writer_lock=None, standalone=False, *,
        settings=None, backup_startup=None, backup_recovery=None, backup_restart=None,
        startup_issue=None, backup_unavailable_reason=None, backup_restart_current=None,
        backup_cancellation=None, drive_workflow=None,
    ):
        super().__init__(application_id=APP_ID,
                         flags=(Gio.ApplicationFlags.NON_UNIQUE if standalone
                                else Gio.ApplicationFlags.FLAGS_NONE))
        self._launcher_icon = None
        if sys.platform == "linux":
            self.add_main_option(
                "icon", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                "Use the icon supplied by the desktop launcher", "PATH",
            )
        self._settings = settings if settings is not None else SettingsStore()
        self._appearance = AppearancePreference(self._settings.theme(), self._settings.save_theme)
        self._writer_lock = writer_lock
        self._startup = None if desktop is not None else GtkStartupCoordinator(
            database, self._build_desktop,
            before_build=self._promote_writer_lock,
        )
        self._desktop = desktop
        self._database = database
        self._backup_startup = backup_startup
        self._backup_recovery = backup_recovery
        self._backup_restart = backup_restart
        self._backup_restart_current = backup_restart_current
        self._startup_issue = startup_issue
        self._startup_complete = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="backups")
        self._backup_busy = False
        self._backup_cancellation = backup_cancellation if backup_cancellation is not None else Event()
        self._shutting_down = False
        self.connect_after("window-removed", self._window_removed)
        self.backup_workflow = None
        self.backup_unavailable_reason = backup_unavailable_reason
        self.backup_startup_error = None
        self.workflows = desktop.workflows if isinstance(desktop, DesktopApplication) else None
        self._catalogue_only = desktop is not None and GtkStartupCoordinator.catalogue_origin(database)
        if desktop is not None and not isinstance(desktop, DesktopApplication):
            raise TypeError("desktop must be a DesktopApplication")
        self._workspace_windows = {}
        self._drive = None if drive_workflow is None else DriveSession(
            drive_workflow, _DriveBackups(self, self._executor),
            post=_post_to_main_loop, changed=self._notify_drive_state,
        )
        self._shell = _WorkspaceWindow(self, None)

    def __getattr__(self, name):
        shell = self.__dict__.get("_shell")
        if shell is None:
            raise AttributeError(name)
        return getattr(shell, name)

    def __setattr__(self, name, value):
        shell = self.__dict__.get("_shell")
        if (
            shell is not None and name not in self.__dict__
            and hasattr(shell, name) and not hasattr(type(self), name)
        ):
            setattr(shell, name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name):
        shell = self.__dict__.get("_shell")
        if shell is not None and name in shell.__dict__ and name not in self.__dict__:
            delattr(shell, name)
        else:
            super().__delattr__(name)

    @property
    def drive(self):
        """The Drive session, or None where copies on Drive are not offered."""
        return self._drive if self.backup_workflow is not None else None

    @property
    def win(self):
        return self._shell.win

    @win.setter
    def win(self, window):
        self._shell.win = window

    @property
    def effects(self):
        return self._shell.effects

    @effects.setter
    def effects(self, effects):
        self._shell.effects = effects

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
                textures = [load_scaled_texture(path, size, size) for size in (32, 64, 128)]
            except GLib.Error:
                continue
            native.set_icon_list(textures)
            return
        LOGGER.warning("Could not load window icon")

    def do_activate(self):
        if self._shutting_down:
            return
        self._shell = _WorkspaceWindow(self, Gtk.ApplicationWindow(application=self))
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

        self._initialize_workspace()
        self.win.present()

    def _initialize_workspace(self):
        try:
            if self._startup_issue is not None:
                raise BackupError(self._startup_issue)
            if self._startup_complete:
                self.build_ui()
                return
            if self._startup is not None and self._startup.needs_catalogue:
                self._open_catalogue_database()
            else:
                desktop = self._desktop if self._startup is None else self._startup.desktop()
                catalogue_only = self._catalogue_only if self._startup is None else (
                    GtkStartupCoordinator.catalogue_origin(self._database)
                )
                self._show_workspace(desktop, catalogue_only)
        except DatabaseWriterLockError:
            raise
        except Exception as error:
            LOGGER.exception("Could not open GTK workspace")
            self._show_recovery(error)

    def _open_catalogue_database(self):
        try:
            desktop = self._startup.initialize_catalogue()
        except (OnboardingError, DatabaseWriterLockError) as error:
            page = FormPage("Початкове налаштування")
            page.body.append(Gtk.Label(label=str(error), wrap=True, xalign=0))
            action(page.add_actions(), "Спробувати ще раз", self._initialize_workspace, "btn-primary")
            self.win.set_child(page.widget)
            return
        self._show_workspace(desktop, True)

    def _show_workspace(self, desktop, catalogue_only):
        self.workflows = desktop.workflows
        self._desktop = desktop
        self._catalogue_only = catalogue_only
        self.build_ui()
        if self._startup_complete:
            return
        if self._backup_startup is not None:
            self.backup_workflow = self._backup_startup()
        self._startup_complete = True
        if self.backup_workflow is not None:
            self.submit_backup(
                self.backup_workflow.run_monthly, lambda _entry: self._start_automatic_drive_copies(),
                self._schedule_failed,
            )

    def _schedule_failed(self, error):
        self.backup_startup_error = str(error)
        LOGGER.warning("Scheduled database backup failed: %s", error)
        self._start_automatic_drive_copies()

    def _start_automatic_drive_copies(self):
        if self.drive is not None:
            self.drive.start_automatic()

    def submit_backup(self, operation, completed, failed, *, inventory_changed=True, origin=None):
        if self._backup_busy or self._shutting_down:
            failed(BackupError("Зачекайте на завершення операції з резервними копіями"))
            return

        def deliver(future):
            try:
                self._backup_busy = False
                if self._shutting_down:
                    return GLib.SOURCE_REMOVE
                try:
                    result = future.result()
                except Exception as error:
                    failed(error)
                else:
                    completed(result)
                self._notify_backup_state(inventory_changed=inventory_changed, origin=origin)
            finally:
                self.release()
            return GLib.SOURCE_REMOVE

        self.hold()
        self._backup_busy = True
        future = self._executor.submit(operation)
        future.add_done_callback(lambda done: GLib.idle_add(deliver, done))
        self._notify_backup_state()

    def _notify_backup_state(self, *, inventory_changed=False, origin=None):
        for shell in self._workspace_windows.values():
            shell.backup_settings.backup_state_changed(
                self._backup_busy, inventory_changed=inventory_changed and shell is not origin,
            )

    def _notify_drive_state(self):
        for shell in self._workspace_windows.values():
            shell.backup_settings.drive_state_changed()

    def restart_with_backup(self, candidate):
        self._backup_restart(candidate)

    def _window_removed(self, _application, _window):
        shell = self._workspace_windows.pop(_window, None)
        if shell is not None:
            shell._closed = True
        if not self.get_windows():
            self._begin_shutdown()

    def _begin_shutdown(self):
        self._shutting_down = True
        self._backup_cancellation.set()
        if self._drive is not None:
            self._drive.close()

    def do_shutdown(self):
        self._begin_shutdown()
        self._executor.shutdown(wait=True, cancel_futures=True)
        Gtk.Application.do_shutdown(self)

    def _show_recovery(self, error):
        page = FormPage("Не вдалося відкрити базу даних")
        status = feedback()
        status.set_margin_top(24)
        page.body.append(status)
        status.set_text(str(error))
        present_feedback(status)
        previous = ()
        workflow = None
        if self._backup_recovery is not None:
            try:
                workflow, previous = self._backup_recovery(error)
            except BackupError as recovery_error:
                status.set_text(f"{error}\n{recovery_error}")
        if previous:
            choices = KeyDropDown()
            choices.replace_choices((entry, str(entry.path)) for entry in previous)
            section = page.add_section(
                "Повернення до попередньої бази",
                "Застосунок перезапуститься з вибраною базою даних.",
            )
            choice_row(section, "База даних", choices)

        footer = page.add_actions()
        action(footer, "Скасувати", self.win.close)
        if self._backup_restart_current is not None:
            def restart_current():
                try:
                    self._backup_restart_current()
                except (OSError, BackupError) as problem:
                    status.set_text(str(problem))
                    present_feedback(status)

            action(footer, "Перезапустити з поточною базою", restart_current,
                   "btn-secondary" if previous else "btn-primary")
        if previous:
            def failed(problem):
                status.set_text(str(problem))
                present_feedback(status)
                restore.set_sensitive(True)

            def restart(entry):
                try:
                    self.restart_with_backup(entry)
                except (OSError, BackupError) as problem:
                    failed(problem)

            def restore_selected():
                entry = choices.get_selected_key()
                restore.set_sensitive(False)
                self.submit_backup(lambda: workflow.prepare_switch(entry), restart, failed)

            restore = action(footer, "Підтвердити й перезапустити", restore_selected, "btn-primary")
        self.win.set_child(page.widget)
        present_feedback(status)

    def _build_desktop(self, *, database, clock=kyiv_clock):
        """Build ordinary GTK workflows after startup coordination."""
        return build_desktop_application(database=database, clock=clock)

    def _promote_writer_lock(self):
        """Add inode locking after publication before desktop composition opens it."""
        if self._writer_lock is not None:
            self._writer_lock.promote()

    def build_ui(self):
        if self.workflows is None and self._startup is not None:
            if self._startup.needs_catalogue:
                self._desktop = self._startup.initialize_catalogue()
            else:
                self._desktop = self._startup.desktop()
            self.workflows = self._desktop.workflows
            self._catalogue_only = GtkStartupCoordinator.catalogue_origin(self._database)
        build_shell(self._shell, self._appearance, catalogue_only=self._catalogue_only)
        self._shell._start_shell_navigation()
        if self.win in self.get_windows():
            self._workspace_windows[self.win] = self._shell
        self._shell.backup_settings.backup_state_changed(self._backup_busy)
