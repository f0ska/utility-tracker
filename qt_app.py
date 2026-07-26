import argparse
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtGui import QIcon

from application import build_desktop_application
from paths import database_path, icon_source_path
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell


def preview_database_path(
    requested_path: str,
    production_path: str | os.PathLike[str] | None = None,
) -> Path:
    requested = Path(requested_path).expanduser()
    if not requested.is_file():
        raise ValueError("Qt preview database must be an existing file")

    production = Path(
        database_path() if production_path is None else production_path
    ).expanduser()
    if requested.resolve() == production.resolve():
        raise ValueError("Qt preview cannot use the production database")
    if production.exists() and os.path.samefile(requested, production):
        raise ValueError("Qt preview cannot use the production database inode")
    return requested.resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the experimental UtilityTracker Qt adapter",
    )
    parser.add_argument(
        "--database",
        required=True,
        metavar="PATH",
        help="existing isolated preview database (production is rejected)",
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
    try:
        preview_path = preview_database_path(parsed.database)
    except ValueError as error:
        parser.error(str(error))

    application = create_qt_application([sys.argv[0]])
    application.setWindowIcon(QIcon(icon_source_path()))
    desktop = build_desktop_application(connection_factory(preview_path))
    shell = QtShell(desktop.workflows)
    shell.show()
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
