"""Read-only access to the GTK backup registry for production-path checks."""

import json
from pathlib import Path
from typing import TypedDict

from paths import user_state_dir

# The context of ordinary launches; explicitly opened databases have their own.
DEFAULT_CONTEXT = "default"


class FileRecord(TypedDict):
    path: str
    date: str
    size: int
    restored: bool
    identity: tuple[int, int]


class BackupContext(TypedDict):
    selected: str
    members: dict[str, FileRecord]
    pending: dict[str, FileRecord]
    monthly: dict[str, FileRecord]
    last_month: str


def backup_registry_path() -> Path:
    return Path(user_state_dir()) / "gtk-backups.json"


def read_backup_registry(path: Path) -> dict[str, BackupContext]:
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def registered_production_paths() -> tuple[Path, ...]:
    return tuple(
        Path(path)
        for context in read_backup_registry(backup_registry_path()).values()
        for path, record in (*context["members"].items(), *context["pending"].items())
        if record["restored"]
    )
