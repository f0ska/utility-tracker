"""Owned packaged-Qt SQLite lifecycle; preview deliberately does not use it."""
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, ContextManager

import db
from application.desktop.household_workflow import kyiv_clock
from database_safety import validate_preview_database_paths
from paths import (
    PackagedDataPathError,
    legacy_database_candidates,
    packaged_qt_database_path,
)


class PackagedDatabaseError(RuntimeError):
    pass


class PackagedDatabaseDirectoryError(PackagedDatabaseError):
    pass


class PackagedDatabaseContentionError(PackagedDatabaseError):
    pass


class PackagedDatabaseLockError(PackagedDatabaseError):
    pass


class PackagedDatabaseInitializationError(PackagedDatabaseError):
    pass


def _normalize_packaged_database_path(path: Path | None = None) -> Path:
    try:
        candidate = packaged_qt_database_path() if path is None else Path(path)
        return candidate.expanduser().resolve()
    except (OSError, RuntimeError) as error:
        raise PackagedDataPathError("Cannot resolve packaged Qt data location") from error


def _reject_legacy_database_alias(database: Path) -> None:
    try:
        candidates = legacy_database_candidates()
    except (OSError, RuntimeError) as error:
        raise PackagedDataPathError(
            "Cannot validate packaged Qt data location against GTK storage"
        ) from error
    if database in candidates:
        raise PackagedDataPathError(
            "Packaged Qt data location cannot use a GTK database location"
        )


class _PackagedQtWriterLock:
    """Adjacent canonical-path lock owned solely by packaged Qt."""

    def __init__(self, database: Path):
        self._database = database
        self._handle = None

    def acquire(self) -> None:
        try:
            self._database.parent.mkdir(parents=True, exist_ok=True)
            handle = (self._database.parent / f".{self._database.name}.lock").open("a+")
        except OSError as error:
            raise PackagedDatabaseLockError("Cannot create packaged Qt database lock") from error
        try:
            if _fcntl is not None:
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            elif _msvcrt is not None:  # pragma: no cover - Windows CI gate
                handle.seek(0)
                if handle.read(1) == "":
                    handle.write("0")
                    handle.flush()
                handle.seek(0)
                _msvcrt.locking(handle.fileno(), _msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - unsupported platform rejected by paths
                raise PackagedDatabaseLockError("Packaged Qt database locking is unavailable")
        except BlockingIOError as error:
            handle.close()
            raise PackagedDatabaseContentionError(
                "Packaged Qt database is already open by another process"
            ) from error
        except OSError as error:
            handle.close()
            # msvcrt.locking reports an already-locked byte as a generic
            # PermissionError/OSError rather than BlockingIOError.
            if _msvcrt is not None and error.errno in {11, 13}:
                raise PackagedDatabaseContentionError(
                    "Packaged Qt database is already open by another process"
                ) from error
            raise PackagedDatabaseLockError("Cannot acquire packaged Qt database lock") from error
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        if _fcntl is not None:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
        elif _msvcrt is not None:  # pragma: no cover - Windows CI gate
            handle.seek(0)
            _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)
        handle.close()


try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows gate
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX gate
    _msvcrt = None


@dataclass(frozen=True)
class PackagedQtDatabase:
    path: Path
    connection_factory: Callable[[], ContextManager[sqlite3.Connection]]


def _connection_factory(database: Path):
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


@contextmanager
def open_packaged_qt_database(
    path: Path | None = None,
    clock=kyiv_clock,
    now: datetime | None = None,
):
    """Hold the adjacent writer lock from durable-path setup through shutdown."""
    database = _normalize_packaged_database_path(path)
    _reject_legacy_database_alias(database)
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise PackagedDatabaseDirectoryError(
            "Cannot create packaged Qt data directory"
        ) from error
    lock = _PackagedQtWriterLock(database)
    lock.acquire()
    try:
        try:
            initialization_now = now if now is not None else clock()
            db.init_db(database, now=initialization_now, desktop=True)
        except (OSError, sqlite3.Error, RuntimeError) as error:
            raise PackagedDatabaseInitializationError(
                "Cannot initialize packaged Qt database"
            ) from error
        yield PackagedQtDatabase(database, _connection_factory(database))
    finally:
        lock.release()


def validate_preview_backup_paths(source: str, destination: str) -> tuple[Path, Path]:
    """Validate against all known production targets before backup creation."""
    return validate_preview_database_paths(
        source,
        destination,
        (packaged_qt_database_path(), *legacy_database_candidates()),
    )
