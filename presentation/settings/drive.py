"""The Google Drive connection and its commands on the settings page."""
from collections.abc import Callable
from typing import Protocol

from application.backups import BackupContent
from application.drive_copies import (
    DriveActivity,
    DriveConnection,
    DriveCopy,
    DriveCopyFailure,
    DriveProblem,
    DriveStatus,
)
from presentation.drive_copies import (
    GOOGLE_CONNECTIONS_URL,
    drive_activity_message,
    drive_disconnected_message,
    drive_last_failure_message,
    drive_last_success_message,
    drive_problem_message,
    drive_status_message,
)
from presentation.views import Command, PageForm, Text


class DriveService(Protocol):
    """Drive operations of the application; status holds what every window shows about them."""

    status: DriveStatus

    def refresh(self) -> None: ...

    def connect(self, open_browser: Callable[[str], bool]) -> None: ...

    def disconnect(self) -> None: ...

    def copy_now(self) -> None: ...

    def download(
        self, copy: DriveCopy, completed: Callable[[BackupContent], None], wanted: Callable[[], bool],
    ) -> None: ...

    def cancel(self) -> None: ...


class DriveProvider(Protocol):
    @property
    def drive(self) -> DriveService | None: ...


class DriveSettings:
    """The section of one window; it stays hidden where copies on Drive are not offered."""

    def __init__(self, provider: DriveProvider, view: PageForm):
        self._provider = provider
        self._view = view
        self._backup_busy = False
        self._schedule_enabled = True
        self._commanded = False
        self._known_copy_failure: DriveCopyFailure | None = None
        self._closed = False

        self.section = view.add_section(
            'Google Диск',
            'Щомісячні копії також зберігаються на вашому Google Диску в папці «Комуналка».',
        )
        self.section.set_visible(False)
        self.connection = self.section.add_text('', link=GOOGLE_CONNECTIONS_URL)
        self.last_success = self.section.add_text('')
        self.schedule_off = self.section.add_text(
            'Щомісячне копіювання вимкнено, тому на Диск копіює лише команда «Скопіювати зараз».'
        )
        self.privacy = self.section.add_text(
            'Кожна копія містить усю базу програми, зокрема назви й адреси осель, номери особових '
            'рахунків, показники, тарифи, нарахування та оплати. Програма додатково не шифрує копії.'
        )
        self.progress = self.section.add_status()
        self.alert = view.add_feedback(self.section)
        commands = self.section.add_commands()
        self._cancel = commands.add('Скасувати', self._cancel_operation)
        self._disconnect = commands.add('Відключити', self._confirm_disconnect)
        self._copy = commands.add('Скопіювати зараз', self._copy_now, role='primary')
        self._connect = commands.add('Підключити Google Диск', self._connect_drive, role='primary')

    def open(self) -> None:
        """Show the current state and ask for a new list when the page opens."""
        drive = self._provider.drive
        if drive is not None:
            drive.refresh()
        self.sync()

    def close(self) -> None:
        self._closed = True

    def set_schedule(self, enabled: bool) -> None:
        """Take the saved monthly schedule, which also controls automatic copies on Drive."""
        self._schedule_enabled = enabled
        self.sync()

    def set_backup_busy(self, busy: bool) -> None:
        self._backup_busy = busy
        self.sync()

    def download(self, copy: DriveCopy, completed: Callable[[BackupContent], None]) -> None:
        self._command(lambda drive: drive.download(copy, completed, wanted=lambda: not self._closed))

    def _command(self, run: Callable[[DriveService], None]) -> None:
        drive = self._provider.drive
        # The commands are shown only with a Drive.
        assert drive is not None
        self._commanded = True
        self._known_copy_failure = drive.status.view.last_failure
        run(drive)

    def _copy_now(self) -> None:
        self._command(lambda drive: drive.copy_now())

    def _connect_drive(self) -> None:
        self._command(lambda drive: drive.connect(self._view.open_address))

    def _cancel_operation(self) -> None:
        drive = self._provider.drive
        assert drive is not None
        drive.cancel()

    def _confirm_disconnect(self) -> None:
        self._view.confirm(
            'Відключити Google Диск',
            (
                'Уже створені копії залишаться на Google Диску, доки ви їх не видалите.',
                "Google скасує доступ програми для всього акаунта. На інших комп'ютерах "
                'із цим Google-акаунтом Диск потрібно буде підключити знову.',
            ),
            'Відключити', lambda: self._command(lambda drive: drive.disconnect()), destructive=True,
        )

    # State

    def sync(self) -> None:
        drive = self._provider.drive
        self.section.set_visible(drive is not None)
        if drive is None:
            return
        status = drive.status
        view, activity = status.view, status.activity
        connected = view.connection is DriveConnection.CONNECTED
        self._show_connection(status)
        _show(self.last_success, drive_last_success_message(view) if view.can_disconnect else '')
        self.schedule_off.set_visible(connected and not self._schedule_enabled)
        self.privacy.set_visible(not connected and view.unavailable is None)
        _show(self.progress, drive_activity_message(activity) if activity is not None else '')

        connecting = activity is DriveActivity.CONNECTING
        for command, visible, enabled in (
            (self._cancel, activity in (DriveActivity.CONNECTING, DriveActivity.DOWNLOADING), status.can_cancel),
            (self._disconnect, view.can_disconnect, activity is None),
            (self._copy, view.can_copy, activity is None and not self._backup_busy),
            (self._connect, view.can_connect and not connecting, activity is None),
        ):
            _sync_command(command, visible=visible, enabled=enabled)
        self._show_failures(status)

    def _show_connection(self, status: DriveStatus) -> None:
        view = status.view
        text = drive_status_message(view)
        if status.revoked is not None and view.connection is DriveConnection.NOT_CONNECTED:
            disconnected = drive_disconnected_message(status.revoked)
            text = disconnected if view.unavailable is None else f'{disconnected}\n{text}'
        self.connection.set_text(text)

    def _show_failures(self, status: DriveStatus) -> None:
        listing = None if status.list_failure is None else DriveProblem(
            DriveActivity.LISTING, status.list_failure,
        )
        messages = [drive_last_failure_message(status.view)]
        messages.extend(
            drive_problem_message(problem) for problem in (status.problem, listing) if problem is not None
        )
        message = '\n'.join(filter(None, messages))
        reveal = False
        if status.activity is None and self._commanded:
            self._commanded = False
            copy_failure = status.view.last_failure
            reveal = bool(status.problem or status.list_failure) or (
                copy_failure is not None and copy_failure != self._known_copy_failure
            )
        # Only the outcome of a command of this window may move the focus.
        if reveal:
            self.alert.show(message)
        else:
            self.alert.set_text(message)


def _show(text: Text, message: str) -> None:
    text.set_text(message)
    text.set_visible(bool(message))


def _sync_command(command: Command, *, visible: bool, enabled: bool) -> None:
    command.set_visible(visible)
    command.set_enabled(enabled)
