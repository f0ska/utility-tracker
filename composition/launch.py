"""Launch of a desktop application: its arguments, database, locks and recovery."""
import argparse
import logging
import os
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from threading import Event
from typing import Any, Protocol

import db
from adapters.google_drive import build_drive_workflow
from adapters.linux_menu import appimage_menu_entry
from adapters.onboarding_sqlite import (
    OnboardingPersistenceError,
    SQLiteCatalogueInitialConfiguration,
)
from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups, update_copies_directory
from adapters.updates import build_update_services
from application.backups import BackupEntry, BackupError, BackupWorkflow
from application.desktop.household_workflow import kyiv_clock
from application.drive_copies import DriveWorkflow
from application.onboarding import OnboardingError
from application.updates import UpdateInstaller, UpdateServices
from composition import DesktopApplication, build_desktop_application
from composition.backup_session import BackupSession
from composition.update_session import UpdateSession
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from paths import former_packaged_qt_database_path
from presentation.command_errors import opening_error_message, storage_error_message
from presentation.settings.menu import MenuEntry
from presentation.startup import Recovery

LOGGER = logging.getLogger("utilitytracker.launch")


class LaunchView(Protocol):
    """The window content a launch asks for; each call replaces the previous one."""

    def show_workspace(self, desktop: DesktopApplication) -> None: ...

    def show_first_run_failure(self, error: Exception) -> None:
        """Offer another attempt, which presents the launch again."""
        ...

    def show_recovery(self, recovery: Recovery) -> None: ...


def _no_backups() -> None:
    return None


def _no_restart(*_entry: BackupEntry) -> object:
    raise BackupError("Перезапуск недоступний")


def _no_history(_reason: object) -> tuple[None, tuple[()]]:
    return None, ()


@dataclass
class WorkspaceLaunch:
    """The database selected for this process and the steps that open it.

    commit and the restarts raise BackupError or OSError on failure.
    """

    database: Path | None = None
    desktop: DesktopApplication | None = None
    standalone: bool = False
    writer_lock: DatabaseWriterLock | None = None
    settings: SettingsStore = field(default_factory=SettingsStore)
    issue: str | None = None
    # Record the opened database as selected and return its backups, if it has any.
    commit: Callable[[], BackupWorkflow | None] = _no_backups
    # Find the databases that can replace one that did not open.
    recover: Callable[[object], tuple[BackupWorkflow | None, tuple[BackupEntry, ...]]] = _no_history
    restart_with: Callable[[BackupEntry], object] = _no_restart
    restart_current: Callable[[], object] | None = None
    # Start again with the opened database.
    restart_same: Callable[[], object] = _no_restart
    cancellation: Event = field(default_factory=Event)
    drive_workflow: DriveWorkflow | None = None
    updates: UpdateServices = field(default_factory=build_update_services)
    menu: MenuEntry | None = field(default_factory=appimage_menu_entry)

    def __post_init__(self) -> None:
        self._absent = self.database is not None and not os.path.lexists(self.database)
        self._published = False
        self._committed = False

    @cached_property
    def catalogue_only(self) -> bool:
        """Whether the opened database began as an empty catalogue instead of older data."""
        return (
            self.database is not None
            and db.database_origin(self.database) == db.CATALOGUE_DATABASE_ORIGIN
        )

    def backup_session(self, post: Callable[[Callable[[], None]], None]) -> BackupSession:
        return BackupSession(
            post=post, cancellation=self.cancellation, drive_workflow=self.drive_workflow,
        )

    def update_session(
        self, post: Callable[[Callable[[], None]], None], *,
        backups: BackupSession | None = None, restart: Callable[[UpdateInstaller], None] | None = None,
    ) -> UpdateSession:
        """Create the session of updates; a desktop that installs them supplies backups and restart."""
        return UpdateSession(
            self.updates, post=post, copies=update_copies_directory(), backups=backups, restart=restart,
        )

    def open(self) -> DesktopApplication:
        """Compose the workflows once, first creating the database if it was absent."""
        if self.desktop is None:
            if self._absent:
                self._create_catalogue_database()
            self.desktop = build_desktop_application(database=self.database, clock=kyiv_clock)
        return self.desktop

    def _create_catalogue_database(self) -> None:
        if self.database is not None and not self._published:
            try:
                SQLiteCatalogueInitialConfiguration(self.database, now=kyiv_clock()).complete()
            except OnboardingPersistenceError as error:
                raise OnboardingError(str(error)) from error
            self._published = True
        if self.writer_lock is not None:
            self.writer_lock.promote()

    def present(self, view: LaunchView, backups: BackupSession) -> None:
        """Show the workspace, or what prevents it; call again for a new window or attempt.

        The selection is recorded and backups start only after the workspace is shown.
        """
        try:
            if self.issue is not None:
                raise BackupError(self.issue)
            try:
                desktop = self.open()
            except (OnboardingError, DatabaseWriterLockError) as error:
                view.show_first_run_failure(error)
                return
            view.show_workspace(desktop)
            if not self._committed:
                workflow = self.commit()
                self._committed = True
                backups.start(workflow)
        except Exception as error:
            LOGGER.exception("Could not open the workspace")
            view.show_recovery(self._recovery(error))

    def _recovery(self, error: Exception) -> Recovery:
        message, workflow, previous = opening_error_message(error), None, ()
        try:
            workflow, previous = self.recover(error)
        except BackupError as recovery_error:
            message = f"{message}\n{storage_error_message(recovery_error)}"
        return Recovery(message, workflow, previous, self.restart_current)


class DesktopProcess(Protocol):
    def run(self, argv: list[str], /) -> int:
        """Run the main loop, and return after the backup session is closed."""
        ...


def _launch_arguments(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--database")
    parser.add_argument("--backup-handoff", nargs=2)
    return parser.parse_known_args(argv[1:])


def _check_sqlite_argument(path: Path) -> None:
    try:
        if not path.is_file():
            raise ValueError("not a regular file")
        with path.open("rb") as database:
            if database.read(16) != b"SQLite format 3\x00":
                raise ValueError("not a SQLite database")
    except (OSError, ValueError) as error:
        raise ValueError(f"Invalid --database path {path}: {error}") from error


def _report_former_packaged_database(working: Path) -> None:
    """Name the separate database of earlier packaged versions, which no launch opens on its own."""
    former = former_packaged_qt_database_path()
    if former != working and os.path.lexists(former):
        LOGGER.warning(
            "Базу даних колишньої окремої версії Qt не використано: %s. "
            "Її дані можна відновити з цього файлу в налаштуваннях.", former,
        )


def run_desktop(
    argv: Sequence[str], default_database: Callable[[], str | os.PathLike[str]],
    create: Callable[[WorkspaceLaunch], DesktopProcess], *,
    settings: SettingsStore, restart: Callable[[list[str]], Any],
) -> int:
    """Select and lock a database, then run a desktop on it with the toolkit's arguments.

    restart receives the complete arguments of the next launch, program name first.
    It replaces this process, or records them for a start after this function returns.
    Raise for an explicit database that cannot be used or a database open elsewhere.
    """
    options, remaining = _launch_arguments(argv)
    toolkit_argv = [argv[0], *remaining]
    explicit = Path(options.database) if options.database is not None else None
    outgoing = Path(options.backup_handoff[0]) if options.backup_handoff else explicit
    registry = SQLiteBackups(settings=settings)
    cancellation = Event()
    guard = registry.launch_guard()
    try:
        guard.acquire()
        selection = registry.select(outgoing if explicit is not None else None, default_database)
    except (BackupError, DatabaseWriterLockError, OSError, ValueError) as error:
        guard.release()
        if explicit is not None:
            raise
        # A desktop icon has no terminal. A separate application instance shows
        # the message even while another window owns the ordinary one.
        message = WorkspaceLaunch(standalone=True, settings=settings, issue=storage_error_message(error))
        return create(message).run(toolkit_argv) or 2
    if explicit is None:
        _report_former_packaged_database(selection.path)
    with ExitStack() as locks:
        candidate = None
        issue = None
        with guard:
            writer_lock = locks.enter_context(DatabaseWriterLock(selection.path))
            candidate_lock = writer_lock
            database = selection.path
            if options.backup_handoff:
                try:
                    if selection.path != outgoing:
                        raise BackupError("Активна база даних змінилася. Запустіть застосунок знову.")
                    prepared = registry.resolve_candidate(selection, Path(options.backup_handoff[1]))
                    if explicit is not None and explicit != prepared.path:
                        raise BackupError("Вибрана база не відповідає файлу відновлення")
                except BackupError as error:
                    issue = storage_error_message(error)
                else:
                    candidate_lock = locks.enter_context(DatabaseWriterLock(prepared.path))
                    candidate = prepared
                    database = candidate.path

        if issue is None and candidate is None:
            issue = selection.reason
        if candidate is not None or (issue is None and (selection.standalone or selection.recorded)):
            try:
                _check_sqlite_argument(database)
            except ValueError as error:
                if candidate is None and not selection.recorded:
                    raise
                issue = storage_error_message(error)

        def restart_with(entry: BackupEntry) -> object:
            args = list(toolkit_argv)
            if selection.standalone:
                args.extend(("--database", str(entry.path)))
            args.extend(("--backup-handoff", str(selection.path), str(entry.path)))
            return restart(args)

        def restart_selected() -> object:
            args = list(toolkit_argv)
            if selection.standalone:
                args.extend(("--database", str(selection.path)))
            return restart(args)

        restart_current = None
        if options.backup_handoff and selection.reason is None:
            try:
                _check_sqlite_argument(selection.path)
            except ValueError:
                pass
            else:
                restart_current = restart_selected

        def commit() -> BackupWorkflow:
            nonlocal selection
            if candidate is not None:
                with registry.launch_guard():
                    selection = registry.commit_switch(selection, candidate)
                    writer_lock.release()
            return registry.bind(selection, cancelled=cancellation.is_set)

        def recover(reason: object) -> tuple[BackupWorkflow | None, tuple[BackupEntry, ...]]:
            if not selection.recorded:
                return None, ()
            workflow = registry.bind(replace(selection, reason=str(reason)), cancelled=cancellation.is_set)
            return workflow, workflow.view().previous

        return create(WorkspaceLaunch(
            database=database, writer_lock=candidate_lock, standalone=selection.standalone,
            settings=settings, issue=issue, commit=commit, recover=recover,
            restart_with=restart_with, restart_current=restart_current, restart_same=restart_selected,
            cancellation=cancellation,
            drive_workflow=None if selection.standalone else build_drive_workflow(),
        )).run(toolkit_argv)
