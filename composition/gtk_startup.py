"""Database startup and argument coordination for the GTK launcher."""
import argparse
import os
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from threading import Event

import db
from adapters.google_drive import build_drive_workflow
from adapters.onboarding_sqlite import (
    OnboardingPersistenceError,
    SQLiteCatalogueInitialConfiguration,
)
from adapters.sqlite_backups import SQLiteBackups
from application.backups import BackupError
from application.desktop.household_workflow import kyiv_clock
from application.onboarding import OnboardingError
from database_safety import DatabaseWriterLockError


def prepare_gtk_arguments(argv, default_database):
    """Select an explicit existing SQLite database and preserve GTK arguments."""
    options, remaining = _launch_arguments(argv)
    if options.database is None:
        return default_database(), False, [argv[0], *remaining]
    path = Path(options.database).expanduser().resolve()
    _check_sqlite_argument(path)
    return path, True, [argv[0], *remaining]


def _launch_arguments(argv):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--database")
    parser.add_argument("--backup-handoff", nargs=2)
    return parser.parse_known_args(argv[1:])


def _check_sqlite_argument(path):
    try:
        if not path.is_file():
            raise ValueError("not a regular file")
        with path.open("rb") as database:
            if database.read(16) != b"SQLite format 3\x00":
                raise ValueError("not a SQLite database")
    except (OSError, ValueError) as error:
        raise ValueError(f"Invalid --database path {path}: {error}") from error


def run_gtk_application(argv, default_database, lock_factory, app_factory):
    database, standalone, gtk_argv = prepare_gtk_arguments(argv, default_database)
    with lock_factory(database) as writer_lock:
        app = app_factory(database=database, writer_lock=writer_lock, standalone=standalone)
        return app.run(gtk_argv)


def run_gtk_with_backups(argv, default_database, lock_factory, app_factory, *, settings, restart):
    """Resolve and lock the launch selection before handing control to GTK."""
    options, remaining = _launch_arguments(argv)
    gtk_argv = [argv[0], *remaining]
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
        app = app_factory(
            database=None, writer_lock=None, standalone=True,
            settings=settings, startup_issue=str(error),
        )
        return app.run(gtk_argv) or 2
    with ExitStack() as locks:
        candidate = None
        issue = None
        with guard:
            writer_lock = locks.enter_context(lock_factory(selection.path))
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
                    issue = str(error)
                else:
                    candidate_lock = locks.enter_context(lock_factory(prepared.path))
                    candidate = prepared
                    database = candidate.path

        if issue is None and candidate is None and selection.available:
            issue = selection.reason
        if candidate is not None or (issue is None and (selection.standalone or selection.recorded)):
            try:
                _check_sqlite_argument(database)
            except ValueError as error:
                if candidate is None and not selection.recorded:
                    raise
                issue = str(error)

        def restart_with(entry):
            args = list(gtk_argv)
            if selection.standalone:
                args.extend(("--database", str(entry.path)))
            args.extend(("--backup-handoff", str(selection.path), str(entry.path)))
            return restart(args)

        def restart_selected():
            args = list(gtk_argv)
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

        def commit():
            nonlocal selection
            if candidate is not None:
                with registry.launch_guard():
                    selection = registry.commit_switch(selection, candidate)
                    writer_lock.release()
            return registry.bind(selection, cancelled=cancellation.is_set) if selection.available else None

        def recover(reason):
            if not selection.recorded:
                return None, ()
            workflow = registry.bind(replace(selection, reason=str(reason)), cancelled=cancellation.is_set)
            return workflow, workflow.view().previous

        app = app_factory(
            database=database, writer_lock=candidate_lock, standalone=selection.standalone,
            settings=settings, backup_startup=commit, backup_recovery=recover,
            backup_restart=restart_with, startup_issue=issue,
            backup_restart_current=restart_current,
            backup_cancellation=cancellation,
            backup_unavailable_reason=selection.reason if not selection.available else None,
            drive_workflow=None if selection.standalone else build_drive_workflow(),
        )
        return app.run(gtk_argv)


class GtkStartupCoordinator:
    """Publishes a catalogue database before composing GTK for a fresh target."""
    def __init__(
        self, database, build_application, before_build=None, clock=kyiv_clock,
    ):
        self._database = database
        self._build_application = build_application
        self._before_build = before_build
        self._clock = clock
        self.needs_catalogue = database is not None and not os.path.lexists(database)
        self._published = False

    def desktop(self):
        if self.needs_catalogue:
            return None
        return self._build_application(database=self._database, clock=self._clock)

    @staticmethod
    def catalogue_origin(database):
        return database is not None and db.database_origin(database) == db.CATALOGUE_DATABASE_ORIGIN

    def initialize_catalogue(self):
        """Provision the default GTK shell before any household has been created."""
        if not self.needs_catalogue:
            raise OnboardingError("Початкове налаштування вже завершено")
        if not self._published:
            try:
                SQLiteCatalogueInitialConfiguration(self._database, now=self._clock()).complete()
            except OnboardingPersistenceError as error:
                raise OnboardingError(str(error)) from error
            self._published = True
        if self._before_build is not None:
            self._before_build()
        desktop = self._build_application(database=self._database, clock=self._clock)
        self.needs_catalogue = False
        return desktop
