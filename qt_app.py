import argparse
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMessageBox

from application import build_desktop_application
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
)
from paths import (
    PackagedDataPathError,
    icon_source_path,
    legacy_database_candidates,
    packaged_qt_database_path,
)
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
from qt_ui.shell import QtShell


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
        else (packaged_qt_database_path(), *legacy_database_candidates())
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
        "--prepare-preview-from",
        metavar="SOURCE",
        help=(
            "create --database as a verified SQLite backup of SOURCE and exit"
        ),
    )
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


def main(arguments: list[str] | None = None) -> int:
    parser = build_parser()
    parsed = parser.parse_args(arguments)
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
                application = create_qt_application([sys.argv[0]])
                application.setWindowIcon(QIcon(icon_source_path()))
                desktop = build_desktop_application(
                    connection_factory(preview_path)
                )
                shell = QtShell(desktop.workflows)
                shell.show()
                return application.exec()
        except DatabaseWriterLockError as error:
            parser.error(str(error))

    try:
        with open_packaged_qt_database() as runtime:
            application = create_qt_application([sys.argv[0]])
            application.setWindowIcon(QIcon(icon_source_path()))
            desktop = build_desktop_application(
                runtime.connection_factory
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
        application = create_qt_application([sys.argv[0]])
        QMessageBox.critical(
            None,
            "UtilityTracker storage unavailable",
            message,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
