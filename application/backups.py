"""GTK backup policy and the data shown by its presentation adapters."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol


class BackupError(RuntimeError):
    """A backup operation cannot safely complete."""


class OtherProcessError(BackupError):
    """Another process of the program has a database open or is starting."""


@dataclass(frozen=True)
class BackupEntry:
    path: Path
    date: datetime
    size: int
    identity: tuple[int, int]


@dataclass(frozen=True)
class BackupView:
    enabled: bool
    retention: int
    monthly: tuple[BackupEntry, ...]
    previous: tuple[BackupEntry, ...]


@dataclass(frozen=True)
class BackupContent:
    """A verified copy of the database held in memory, with its Kyiv date and time."""

    content: bytes = field(repr=False)
    date: datetime


class BackupStorage(Protocol):
    def view(self) -> BackupView: ...
    def configure(self, enabled: bool, retention: int) -> None: ...
    def create_manual(self, path: Path) -> BackupEntry: ...
    def copy_current(self) -> BackupContent: ...
    def create_update_copy(self, version: str) -> Path: ...
    def prepare_restore(self, source: Path | BackupEntry | BackupContent) -> BackupEntry: ...
    def prepare_switch(self, entry: BackupEntry) -> BackupEntry: ...
    def delete(self, entry: BackupEntry) -> None: ...
    def run_monthly(self) -> BackupEntry | None: ...


class BackupWorkflow:
    def __init__(self, storage: BackupStorage):
        self._storage = storage

    def view(self) -> BackupView:
        return self._storage.view()

    def configure(self, enabled: bool, retention: int) -> None:
        if type(retention) is not int or retention < 1:
            raise BackupError("Кількість резервних копій має бути додатним цілим числом")
        self._storage.configure(enabled, retention)

    def create_manual(self, path: Path) -> BackupEntry:
        return self._storage.create_manual(path)

    def copy_current(self) -> BackupContent:
        """Return the current database state without adding a backup or leaving a file."""
        return self._storage.copy_current()

    def create_update_copy(self, version: str) -> Path:
        """Keep the current database before an update of this version of the program.

        Raise OtherProcessError, and copy nothing, while another process has a database open.
        """
        return self._storage.create_update_copy(version)

    def prepare_restore(self, source: Path | BackupEntry | BackupContent) -> BackupEntry:
        return self._storage.prepare_restore(source)

    def prepare_switch(self, entry: BackupEntry) -> BackupEntry:
        return self._storage.prepare_switch(entry)

    def delete(self, entry: BackupEntry) -> None:
        self._storage.delete(entry)

    def run_monthly(self) -> BackupEntry | None:
        return self._storage.run_monthly()
