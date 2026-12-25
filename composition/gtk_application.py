"""GTK application and window lifecycle."""
import logging
import os
import sys
from tempfile import NamedTemporaryFile

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from app_logging import APP_LOGGER_NAME
from application.backups import BackupError
from gtk_ui.appearance import apply_theme, load_scaled_texture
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
from presentation.appearance import AppearancePreference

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
    def _backups(self):
        return self._application.backup_session

    @property
    def backup_workflow(self):
        return self._backups.workflow

    @property
    def backup_unavailable_reason(self):
        return self._backups.unavailable_reason

    @property
    def backup_startup_error(self):
        return self._backups.startup_error

    @property
    def drive(self):
        """The Drive session, or None where copies on Drive are not offered."""
        return self._backups.drive

    def download_drive_copy(self, copy, completed):
        self.drive.download(copy, completed, wanted=lambda: not self._closed)

    def submit_backup(self, operation, completed, failed, *, inventory_changed=True):
        self._backups.submit(
            operation, completed, failed, inventory_changed=inventory_changed, origin=self,
        )

    def backup_state_changed(self, busy, *, inventory_changed):
        self.backup_settings.backup_state_changed(busy, inventory_changed=inventory_changed)

    def drive_state_changed(self):
        self.backup_settings.drive_state_changed()

    def restart_with_backup(self, candidate):
        self._application.launch.restart_with(candidate)

    def refresh_log_banner(self):
        if self.win is None or self._closed:
            return GLib.SOURCE_REMOVE
        return super().refresh_log_banner()


def _post_to_main_loop(callback):
    def call():
        callback()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(call)


class UtilityTrackerApp(Gtk.Application):
    copy_retained_amount = GtkShellNavigation.copy_retained_amount

    def __init__(self, launch):
        super().__init__(application_id=APP_ID,
                         flags=(Gio.ApplicationFlags.NON_UNIQUE if launch.standalone
                                else Gio.ApplicationFlags.FLAGS_NONE))
        self._launcher_icon = None
        if sys.platform == "linux":
            self.add_main_option(
                "icon", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                "Use the icon supplied by the desktop launcher", "PATH",
            )
        self.launch = launch
        self.backup_session = launch.backup_session(_post_to_main_loop)
        self._appearance = AppearancePreference(launch.settings.theme(), launch.settings.save_theme)
        self.connect_after("window-removed", self._window_removed)
        self.workflows = None if launch.desktop is None else launch.desktop.workflows
        self._workspace_windows = {}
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
        if self.backup_session.shutting_down:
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
        apply_theme(display, self._appearance.mode)
        install_application_styles(display)

        self._present_launch()
        self.win.present()

    def _present_launch(self):
        self.launch.present(self, self.backup_session)

    def show_first_run_failure(self, error):
        page = FormPage("Початкове налаштування")
        page.body.append(Gtk.Label(label=str(error), wrap=True, xalign=0))
        action(page.add_actions(), "Спробувати ще раз", self._present_launch, "btn-primary")
        self.win.set_child(page.widget)

    def show_workspace(self, desktop):
        self.workflows = desktop.workflows
        self.build_ui()

    def _window_removed(self, _application, _window):
        shell = self._workspace_windows.pop(_window, None)
        if shell is not None:
            shell._closed = True
            self.backup_session.detach(shell)
        if not self.get_windows() and not self.backup_session.shutting_down:
            self.hold()
            self.backup_session.begin_shutdown(self.release)

    def do_shutdown(self):
        self.backup_session.close()
        Gtk.Application.do_shutdown(self)

    def show_recovery(self, recovery):
        page = FormPage("Не вдалося відкрити базу даних")
        status = feedback()
        status.set_margin_top(24)
        page.body.append(status)
        status.set_text(recovery.message)
        previous = recovery.previous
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
        if recovery.restart_current is not None:
            def restart_current():
                try:
                    recovery.restart_current()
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
                    self.launch.restart_with(entry)
                except (OSError, BackupError) as problem:
                    failed(problem)

            def restore_selected():
                entry = choices.get_selected_key()
                restore.set_sensitive(False)
                self.backup_session.submit(
                    lambda: recovery.workflow.prepare_switch(entry), restart, failed,
                )

            restore = action(footer, "Підтвердити й перезапустити", restore_selected, "btn-primary")
        self.win.set_child(page.widget)
        present_feedback(status)

    def build_ui(self):
        if self.workflows is None:
            self.workflows = self.launch.open().workflows
        build_shell(self._shell, self._appearance, catalogue_only=self.launch.catalogue_only)
        self._shell._start_shell_navigation()
        if self.win in self.get_windows():
            self._workspace_windows[self.win] = self._shell
            self.backup_session.attach(self._shell)
        self._shell.backup_settings.backup_state_changed(self.backup_session.busy)
