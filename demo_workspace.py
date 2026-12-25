"""Open the app on fictional data kept apart from the real workspace."""
import argparse
import fcntl
import os
import shutil
import stat
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from application.desktop.household_workflow import kyiv_clock
from db_backup_registry import backup_registry_path, read_backup_registry
from paths import project_path

WORKSPACE_NAME = "utilitytracker-demo"


class DemoWorkspaceError(OSError):
    """The demo workspace cannot be used safely."""


def _claim(workspace: Path) -> int:
    """Lock the private workspace directory until this process and its restarts end."""
    with suppress(FileExistsError):
        workspace.mkdir(mode=0o700)
    try:
        directory = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise DemoWorkspaceError(f"Папка демо має бути звичайною папкою користувача: {workspace}") from error
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid():
            raise DemoWorkspaceError(f"Папка демо належить іншому користувачу: {workspace}")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(directory, 0o700)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise DemoWorkspaceError("Демо вже відкрито. Закрийте його вікно та повторіть команду.") from error
        os.set_inheritable(directory, True)
    except BaseException:
        os.close(directory)
        raise
    return directory


def _clear(directory: int) -> None:
    """Empty the claimed directory, keeping the locked directory itself."""
    for name in os.listdir(directory):
        if stat.S_ISDIR(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            shutil.rmtree(name, dir_fd=directory)
        else:
            os.unlink(name, dir_fd=directory)


def _use_workspace_directories(workspace: Path) -> None:
    for variable, name in (
        ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_CONFIG_HOME", "config"),
    ):
        os.environ[variable] = str(workspace / name)


def _selected_database(workspace: Path) -> Path:
    """Return the database last selected in the demo, creating the initial one if needed."""
    contexts = tuple(read_backup_registry(backup_registry_path()).values())
    if contexts:
        return Path(contexts[-1]["selected"])
    database = workspace / "demo.sqlite3"
    if not database.exists():
        from composition.demo_content import write_demo_database

        with TemporaryDirectory(prefix=".building-", dir=workspace) as building:
            prepared = Path(building) / database.name
            write_demo_database(prepared, kyiv_clock())
            prepared.rename(database)
    return database


def _open_gtk(database: Path) -> int:
    os.execv(sys.executable, [
        sys.executable, project_path("app_gtk.py"), "--database", str(database),
    ])


def _open_qt(database: Path) -> int:
    from app_qt import open_local_database_application

    def existing_database() -> Path:
        # Qt would otherwise offer first-run setup for a missing file.
        if not database.is_file():
            raise DemoWorkspaceError(f"База демо відсутня: {database}")
        return database

    return open_local_database_application(existing_database)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qt", action="store_true", help="open the Qt app instead of GTK")
    parser.add_argument(
        "--recreate", action="store_true", help="delete the existing demo and create a new one",
    )
    options = parser.parse_args(argv)
    workspace = Path(gettempdir()).resolve() / WORKSPACE_NAME
    try:
        directory = _claim(workspace)
        _use_workspace_directories(workspace)
        if options.recreate:
            _clear(directory)
        database = _selected_database(workspace)
        return _open_qt(database) if options.qt else _open_gtk(database)
    except (OSError, ValueError) as error:
        print(f"Не вдалося відкрити демо. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
