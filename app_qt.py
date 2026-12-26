import argparse
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

import db
from adapters.onboarding_sqlite import SQLiteHouseholdInitialConfiguration
from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups
from app_logging import setup_logging
from application.desktop.household_workflow import kyiv_clock
from application.onboarding import HouseholdOnboardingWorkflow
from composition import build_desktop_application
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
)
from db_location import working_database_path
from paths import (
    PackagedDataPathError,
    legacy_database_candidates,
    light_icon_path,
    packaged_qt_database_path,
    resolve_linux_icon,
)
from qt_packaging import resource_path
from qt_storage import (
    PackagedDatabaseContentionError,
    PackagedDatabaseDirectoryError,
    PackagedDatabaseError,
    PackagedDatabaseInitializationError,
    PackagedDatabaseLockError,
    open_packaged_qt_database,
    validate_preview_backup_paths,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.onboarding import QtInitialConfiguration
from qt_ui.shell import QtShell


def _is_catalogue_only(database: Path) -> bool:
    return db.database_origin(database) == db.CATALOGUE_DATABASE_ORIGIN


def _start_interface() -> QApplication:
    return create_qt_application([sys.argv[0]], SettingsStore().theme())


def _uses_source_linux_icon() -> bool:
    return sys.platform == "linux" and not getattr(sys, "frozen", False)


def _application_icon(launcher_icon: str | None = None) -> QIcon:
    if not _uses_source_linux_icon():
        return QIcon(str(resource_path("icon.svg")))
    selected = resolve_linux_icon(launcher_icon)
    icon = QIcon(str(selected))
    if selected != light_icon_path() and icon.pixmap(64, 64).isNull():
        return QIcon(str(light_icon_path()))
    return icon


def preview_database_path(
    requested_path: str,
    production_path: str | os.PathLike[str] | None = None,
) -> Path:
    requested = Path(requested_path).expanduser()
    if not requested.is_file():
        raise ValueError("Qt preview database must be an existing file")

    protected = (
        (Path(production_path).expanduser().resolve(),)
        if production_path is not None
        else (
            packaged_qt_database_path(),
            *legacy_database_candidates(),
        )
    )
    try:
        from database_safety import validate_preview_database_path
        return validate_preview_database_path(requested, protected)
    except ValueError as error:
        raise ValueError("Qt preview cannot use the production database") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the experimental UtilityTracker Qt adapter",
    )
    parser.add_argument(
        "--database",
        required=False,
        metavar="PATH",
        help="existing isolated preview database (starts packaged Qt when omitted)",
    )
    parser.add_argument(
        "--local-database",
        action="store_true",
        help="open the same local database used by the GTK application",
    )
    parser.add_argument(
        "--lock-probe",
        type=float,
        metavar="SECONDS",
        help="hold the packaged writer lock for delivery verification and exit",
    )
    parser.add_argument(
        "--timezone-probe",
        action="store_true",
        help="resolve the Kyiv timezone from the packaged runtime and exit",
    )
    parser.add_argument(
        "--gui-probe",
        type=float,
        metavar="SECONDS",
        help="start Qt, report event-loop readiness, and exit after SECONDS",
    )
    parser.add_argument(
        "--prepare-preview-from",
        metavar="SOURCE",
        help=(
            "create --database as a verified SQLite backup of SOURCE and exit"
        ),
    )
    if _uses_source_linux_icon():
        parser.add_argument("--icon", metavar="PATH", help="use the desktop launcher's icon")
    return parser


def connection_factory(database: Path):
    @contextmanager
    def connections():
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        finally:
            connection.close()

    return connections


class _OnboardingRuntimeOwner:
    """Own a manually-entered packaged storage context until Qt shuts down."""
    def __init__(self, application, context_factory, desktop_builder, shell_factory):
        self._application = application
        self._context_factory = context_factory
        self._desktop_builder = desktop_builder
        self._shell_factory = shell_factory
        self._context = None
        self._entered = False
        self._closed = False

    def start(self):
        context = self._context_factory()
        self._context = context
        try:
            runtime = context.__enter__()
            self._entered = True
            desktop = self._desktop_builder(runtime.connection_factory)
            shell = self._shell_factory(desktop.workflows)
            shell.show()
            self._application._onboarding_runtime_owner = self
            self._application._onboarding_shell = shell
            self._application.aboutToQuit.connect(self.close)
            return shell
        except Exception:
            self.close()
            raise

    def close(self):
        if self._closed:
            return
        self._closed = True
        context, self._context = self._context, None
        if context is not None and self._entered:
            context.__exit__(None, None, None)


def main(arguments: list[str] | None = None) -> int:
    parser = build_parser()
    parsed = parser.parse_args(arguments)
    launcher_icon: str | None = getattr(parsed, "icon", None)
    if parsed.local_database:
        conflicting_modes = []
        if parsed.database is not None:
            conflicting_modes.append("--database")
        if parsed.lock_probe is not None:
            conflicting_modes.append("--lock-probe")
        if parsed.gui_probe is not None:
            conflicting_modes.append("--gui-probe")
        if parsed.timezone_probe:
            conflicting_modes.append("--timezone-probe")
        if parsed.prepare_preview_from is not None:
            conflicting_modes.append("--prepare-preview-from")
        if conflicting_modes:
            parser.error(
                "--local-database cannot be used with "
                + ", ".join(conflicting_modes)
            )
    if parsed.timezone_probe:
        kyiv_clock()
        return 0
    if parsed.gui_probe is not None:
        if parsed.gui_probe < 0:
            parser.error("--gui-probe must be non-negative")
        application = _start_interface()

        def ready():
            print(f"GUI_READY {os.getpid()}", flush=True)
            QTimer.singleShot(round(parsed.gui_probe * 1000), application.quit)

        QTimer.singleShot(0, ready)
        return application.exec()
    if parsed.lock_probe is not None:
        if parsed.lock_probe < 0:
            parser.error("--lock-probe must be non-negative")
        try:
            with open_packaged_qt_database(now=datetime.now()) as runtime:
                print(f"LOCK_READY {runtime.path}", flush=True)
                time.sleep(parsed.lock_probe)
                return 0
        except (PackagedDataPathError, PackagedDatabaseError) as error:
            parser.error(str(error))
    if parsed.prepare_preview_from:
        if not parsed.database:
            parser.error("--prepare-preview-from requires --database")
        try:
            source, destination_path = validate_preview_backup_paths(
                parsed.prepare_preview_from, parsed.database
            )
            destination = create_verified_database_backup_canonical(
                source,
                destination_path,
            )
        except (OSError, sqlite3.Error, ValueError) as error:
            parser.error(str(error))
        print(f"Verified preview database created: {destination}")
        return 0
    if parsed.database:
        try:
            preview_path = preview_database_path(parsed.database)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        try:
            with DatabaseWriterLock(preview_path):
                application = _start_interface()
                application.setWindowIcon(_application_icon(launcher_icon))
                desktop = build_desktop_application(
                    connection_factory(preview_path)
                )
                shell = QtShell(desktop.workflows, catalogue_only=_is_catalogue_only(preview_path))
                shell.show()
                return application.exec()
        except DatabaseWriterLockError as error:
            parser.error(str(error))

    if parsed.local_database:
        return open_local_database_application(working_database_path, launcher_icon)

    # A missing production entry is deliberately not passed to normal storage
    # initialization: it is the only route that may show first-run setup.
    production = packaged_qt_database_path()
    if not os.path.lexists(production):
        initialization_now = kyiv_clock()
        application = _start_interface()
        # A mocked/non-GUI bootstrap cannot present setup; retain the normal
        # storage error path used by command-level callers.
        if not isinstance(application, QApplication):
            return _open_existing_packaged_application(application, launcher_icon)
        application.setWindowIcon(_application_icon(launcher_icon))
        wizard = None
        runtime_owner = None

        def complete():
            nonlocal wizard, runtime_owner
            if wizard is not None:
                wizard.close()
            try:
                runtime_owner = _OnboardingRuntimeOwner(
                    application,
                    lambda: open_packaged_qt_database(production, now=initialization_now),
                    lambda connections: build_desktop_application(
                        connections, clock=kyiv_clock,
                    ),
                    QtShell,
                )
                runtime_owner.start()
            except (OSError, sqlite3.Error, RuntimeError) as error:
                QMessageBox.critical(None, "UtilityTracker storage unavailable", str(error))

        wizard = QtInitialConfiguration(
            HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(production, now=initialization_now)),
            complete,
            application.quit,
        )
        wizard.show()
        return application.exec()

    return _open_existing_packaged_application(launcher_icon=launcher_icon)


def _show_storage_error(message: str) -> int:
    # Keep a reference while the dialog runs: Qt destroys an unowned application.
    _application = _start_interface()
    QMessageBox.critical(None, "UtilityTracker storage unavailable", message)
    return 1


def open_local_database_application(
    select_database: Callable[[], Path], launcher_icon: str | None = None,
) -> int:
    """Run source Qt against GTK storage while holding the shared writer lock."""
    try:
        with ExitStack() as locks:
            try:
                with SQLiteBackups().launch_guard():
                    database = select_database()
                    writer_lock = locks.enter_context(DatabaseWriterLock(database))
            except (OSError, ValueError) as error:
                return _show_storage_error(str(error))
            application = _start_interface()
            application.setWindowIcon(_application_icon(launcher_icon))
            if os.path.lexists(database):
                desktop = build_desktop_application(
                    connection_factory(database), clock=kyiv_clock,
                )
                shell = QtShell(desktop.workflows, catalogue_only=_is_catalogue_only(database))
                shell.show()
                return application.exec()

            wizard = None

            def complete():
                nonlocal wizard
                if wizard is not None:
                    wizard.close()
                try:
                    writer_lock.promote()
                    desktop = build_desktop_application(
                        connection_factory(database), clock=kyiv_clock,
                    )
                    shell = QtShell(desktop.workflows)
                    shell.show()
                    setattr(application, "_local_database_shell", shell)
                except (OSError, sqlite3.Error, RuntimeError) as error:
                    QMessageBox.critical(
                        None, "UtilityTracker storage unavailable", str(error),
                    )

            wizard = QtInitialConfiguration(
                HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(database, now=kyiv_clock())),
                complete,
                application.quit,
            )
            wizard.show()
            return application.exec()
    except DatabaseWriterLockError:
        application = _start_interface()
        QMessageBox.critical(
            None,
            "UtilityTracker database already in use",
            "This database is already used by another UtilityTracker window. "
            "Close the running GTK or Qt window and retry.",
        )
        return 1


def _open_existing_packaged_application(application=None, launcher_icon: str | None = None) -> int:
    try:
        with open_packaged_qt_database(clock=kyiv_clock) as runtime:
            application = application or _start_interface()
            application.setWindowIcon(_application_icon(launcher_icon))
            desktop = build_desktop_application(
                runtime.connection_factory, clock=kyiv_clock,
            )
            shell = QtShell(desktop.workflows)
            shell.show()
            return application.exec()
    except (PackagedDataPathError, PackagedDatabaseError) as error:
        if isinstance(error, PackagedDataPathError):
            message = "A supported durable data location is required. Check XDG_DATA_HOME, HOME, or LOCALAPPDATA."
        elif isinstance(error, PackagedDatabaseDirectoryError):
            message = "The durable data directory cannot be created. Check its permissions and available storage."
        elif isinstance(error, PackagedDatabaseContentionError):
            message = "The packaged database is already open. Close the other UtilityTracker window and try again."
        elif isinstance(error, PackagedDatabaseLockError):
            message = "The packaged database lock cannot be used. Check directory permissions and try again."
        elif isinstance(error, PackagedDatabaseInitializationError):
            message = "The packaged database cannot be initialized. Check its integrity and available storage."
        else:
            message = "The packaged database is unavailable."
        application = application or _start_interface()
        QMessageBox.critical(
            None,
            "UtilityTracker storage unavailable",
            message,
        )
        return 1


if __name__ == "__main__":
    setup_logging()
    raise SystemExit(main())
