"""Selection of the working database when the backup registry names no other file."""
import os
from pathlib import Path

from paths import (
    database_path,
    default_database_path,
    is_packaged,
    old_database_paths,
    project_path,
)


class DatabaseLocationError(OSError):
    """The user must decide which existing database is the working one."""


def existing_old_database() -> Path | None:
    """Return the database that earlier versions would have opened first."""
    return next((path for path in old_database_paths() if os.path.exists(path)), None)


def occupied_target_message(source: str | Path, target: str | Path) -> str:
    return (
        f"База з даними: {source}\n"
        f"Файл у новому розташуванні вже існує: {target}\n"
        "Приберіть файл із нового розташування в інше місце та повторіть перенесення."
    )


def working_database_path() -> Path:
    """Return the default location unless an old one may hold the user's data.

    Call it under the backup launch guard, which excludes a running relocation, and only while
    the backup registry records no selection.
    """
    default = default_database_path()
    # Only a source launch could use the old locations, and the relocation needs its source tree.
    old = None if is_packaged() else existing_old_database()
    if old is not None:
        if not os.path.exists(default):
            raise DatabaseLocationError(
                f"База даних досі у старому розташуванні: {old}\n"
                "Закрийте застосунок і перенесіть її командою:\n"
                f'python3 "{project_path("relocate_database.py")}"'
            )
        raise DatabaseLocationError(
            "Знайдено дві бази даних, і невідомо, яка з них робоча:\n"
            f"{default}\n{old}\n"
            "Приберіть непотрібний файл в інше місце та запустіть застосунок знову."
        )
    return Path(database_path())
