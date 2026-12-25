"""Google Drive connection and copying commands on the GTK Settings route."""
# ruff: noqa: E402
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk, Pango

from application.drive_copies import DriveActivity, DriveConnection, DriveProblem
from gtk_ui.dialogs import confirm_action
from gtk_ui.form_style import FormFeedback, action, actions, present_feedback
from presentation.drive_copies import (
    GOOGLE_CONNECTIONS_URL,
    drive_activity_message,
    drive_disconnected_message,
    drive_last_failure_message,
    drive_last_success_message,
    drive_problem_message,
    drive_status_message,
)


def _open_browser(url):
    try:
        return Gio.AppInfo.launch_default_for_uri(url, None)
    except GLib.Error:
        return False


def _text(style=None):
    label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if style is not None:
        label.add_css_class(style)
    return label


class GtkDriveSettings:
    """The section of one window; the application's Drive session owns the state."""

    def __init__(self, shell, page):
        self.shell = shell
        self._backup_busy = False
        self._schedule_enabled = True
        self._commanded = False
        self._known_copy_failure = None

        self.section = page.add_section(
            "Google Диск",
            "Щомісячні копії також зберігаються на вашому Google Диску в папці «Комуналка».",
        )
        self.section.set_visible(False)
        self.privacy = _text()
        self.privacy.set_label(
            "Кожна копія містить усю базу програми, зокрема назви й адреси осель, номери особових "
            "рахунків, показники, тарифи, нарахування та оплати. Програма додатково не шифрує копії."
        )
        self.connection = _text()
        self.last_success = _text()
        self.schedule_off = _text()
        self.schedule_off.set_label(
            "Щомісячне копіювання вимкнено, тому на Диск копіює лише команда «Скопіювати зараз»."
        )
        self.progress = _text("reminder-banner-info")
        # Unlike feedback(), changes made by background operations must not take the focus.
        self.alert = FormFeedback()
        self.alert.add_css_class("form-error")
        for widget in (
            self.connection, self.last_success, self.schedule_off, self.privacy,
            self.progress, self.alert,
        ):
            self.section.add(widget)

        self.commands = actions()
        self.cancel = action(self.commands, "Скасувати", lambda: self.shell.drive.cancel())
        self.disconnect = action(self.commands, "Відключити", self._confirm_disconnect)
        self.copy = action(
            self.commands, "Скопіювати зараз",
            lambda: self._command(self.shell.drive.copy_now), "btn-primary",
        )
        self.connect = action(
            self.commands, "Підключити Google Диск",
            lambda: self._command(self.shell.drive.connect, _open_browser), "btn-primary",
        )
        self.section.add(self.commands)

    def opened(self):
        """Show the current state and ask for a new list when Settings opens."""
        if self.shell.drive is not None:
            self.shell.drive.refresh()
        self.sync()

    def set_schedule(self, enabled):
        """Take the saved monthly schedule, which also controls automatic copies on Drive."""
        self._schedule_enabled = enabled
        self.sync()

    def set_backup_busy(self, busy):
        self._backup_busy = busy
        self.sync()

    def download(self, copy, completed):
        self._command(self.shell.download_drive_copy, copy, completed)

    def _command(self, command, *arguments):
        self._commanded = True
        self._known_copy_failure = self.shell.drive.status.view.last_failure
        command(*arguments)

    def sync(self):
        drive = self.shell.drive
        self.section.set_visible(drive is not None)
        if drive is None:
            return
        status = drive.status
        view, activity = status.view, status.activity
        connected = view.connection is DriveConnection.CONNECTED
        self._show_connection(status)
        self._show(self.last_success, drive_last_success_message(view) if view.can_disconnect else "")
        self.schedule_off.set_visible(connected and not self._schedule_enabled)
        self.privacy.set_visible(not connected and view.unavailable is None)
        self._show(self.progress, drive_activity_message(activity) if activity is not None else "")

        connecting = activity is DriveActivity.CONNECTING
        self._sync_command(
            self.cancel, activity in (DriveActivity.CONNECTING, DriveActivity.DOWNLOADING),
            status.can_cancel,
        )
        self._sync_command(self.disconnect, view.can_disconnect, activity is None)
        self._sync_command(self.copy, view.can_copy, activity is None and not self._backup_busy)
        self._sync_command(self.connect, view.can_connect and not connecting, activity is None)
        self._show_failures(status)

    def _show_connection(self, status):
        view = status.view
        text = drive_status_message(view)
        if status.revoked is not None and view.connection is DriveConnection.NOT_CONNECTED:
            disconnected = drive_disconnected_message(status.revoked)
            text = disconnected if view.unavailable is None else f"{disconnected}\n{text}"
        markup = GLib.markup_escape_text(text)
        self.connection.set_markup(markup.replace(
            GOOGLE_CONNECTIONS_URL, f'<a href="{GOOGLE_CONNECTIONS_URL}">{GOOGLE_CONNECTIONS_URL}</a>',
        ))

    def _show_failures(self, status):
        listing = None if status.list_failure is None else DriveProblem(
            DriveActivity.LISTING, status.list_failure,
        )
        messages = [drive_last_failure_message(status.view)]
        messages.extend(
            drive_problem_message(problem) for problem in (status.problem, listing)
            if problem is not None
        )
        message = "\n".join(filter(None, messages))
        if message != self.alert.get_text():
            self.alert.set_text(message)
        self.alert.set_visible(bool(message))
        if status.activity is None and self._commanded:
            self._commanded = False
            copy_failure = status.view.last_failure
            if status.problem or status.list_failure or (
                copy_failure is not None and copy_failure != self._known_copy_failure
            ):
                present_feedback(self.alert)

    @staticmethod
    def _show(label, message):
        label.set_label(message)
        label.set_visible(bool(message))

    def _sync_command(self, button, visible, sensitive):
        # GTK would move the focus of a disappearing button and scroll the page.
        if button.has_focus() and not (visible and sensitive):
            self.shell.win.set_focus(None)
        button.set_visible(visible)
        button.set_sensitive(sensitive)

    def _confirm_disconnect(self):
        confirm_action(
            self.shell.win, "Відключити Google Диск",
            (
                "Уже створені копії залишаться на Google Диску, доки ви їх не видалите.",
                "Google скасує доступ програми для всього акаунта. На інших комп'ютерах "
                "із цим Google-акаунтом Диск потрібно буде підключити знову.",
            ),
            "Відключити", lambda: self._command(self.shell.drive.disconnect), destructive=True,
        )
