"""Selection of the working database when the backup registry names no other file."""
import os
from pathlib import Path

from db_backup_registry import (
    DEFAULT_CONTEXT,
    backup_registry_path,
    read_backup_registry,
)
from paths import (
    database_path,
    default_database_path,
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


def relocation_command() -> str:
    return f'python3 "{project_path("relocate_database.py")}"'


def working_database_path() -> Path:
    """Return the default location unless another file may hold the user's data.

    Call it under the backup launch guard, which excludes a running relocation.
    """
    default = default_database_path()
    context = read_backup_registry(backup_registry_path()).get(DEFAULT_CONTEXT)
    if context is not None and str(default) in context["pending"]:
        raise DatabaseLocationError(
            "Перенесення бази даних було перервано.\n"
            f"База з даними: {context['selected']}\n"
            f"Незавершена копія: {default}\n"
            "Якщо файл незавершеної копії існує, приберіть його в інше місце. "
            f"Потім повторіть перенесення командою:\n{relocation_command()}"
        )
    old = existing_old_database()
    if old is not None:
        if not os.path.exists(default):
            raise DatabaseLocationError(
                f"База даних досі у старому розташуванні: {old}\n"
                f"Закрийте застосунок і перенесіть її командою:\n{relocation_command()}"
            )
        if context is None or str(default) not in context["members"]:
            raise DatabaseLocationError(
                "Знайдено дві бази даних, і невідомо, яка з них робоча:\n"
                f"{default}\n{old}\n"
                "Приберіть непотрібний файл в інше місце та запустіть застосунок знову."
            )
    return Path(database_path())
