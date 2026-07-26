import argparse
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer

from paths import database_path
from qt_ui.bootstrap import create_qt_application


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


def main(arguments: list[str] | None = None) -> int:
    parsed = build_parser().parse_args(arguments)
    try:
        preview_database_path(parsed.database)
    except ValueError as error:
        build_parser().error(str(error))

    application = create_qt_application([sys.argv[0]])
    QTimer.singleShot(0, application.quit)
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
