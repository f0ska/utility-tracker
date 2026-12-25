"""Verified, single-file SQLite snapshot publication."""

import ctypes
import errno
import os
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from application.backups import BackupError
from database_safety import verify_database
from db_migrations import NORMALIZED_SCHEMA_VERSION

_LEGACY_COLUMNS = {
    "readings": {"id", "period", "elec_day_reading", "gas_reading", "water_reading"},
    "tariffs": {"service_name", "value"},
    "accounts": {"service_name", "account_number"},
}
_NORMALIZED_COLUMNS = {
    "normalized_state": {"key", "value"},
    "schema_migrations": {"version", "applied_at"},
    "utility_services": {"key", "billing_mode"},
    "charges": {"period", "service_key", "billed"},
}
_SIDECARS = ("-journal", "-wal", "-shm")


def identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino)


def _has_columns(connection: sqlite3.Connection, required: dict[str, set[str]]) -> bool:
    tables = {
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    return all(
        table in tables and columns.issubset(
            row[1] for row in connection.execute(f"PRAGMA table_info({table})")
        )
        for table, columns in required.items()
    )


def _verify(connection: sqlite3.Connection) -> None:
    verify_database(connection)
    if not _has_columns(connection, _LEGACY_COLUMNS):
        raise BackupError("Файл не містить підтримувану базу Utility Tracker")
    normalized = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name IN ('normalized_state', 'schema_migrations')",
    ).fetchone()
    if normalized is not None:
        if not _has_columns(connection, _NORMALIZED_COLUMNS):
            raise BackupError("Неповна структура бази Utility Tracker")
        version = connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        if not isinstance(version, int) or not 1 <= version <= NORMALIZED_SCHEMA_VERSION:
            raise BackupError("Непідтримувана версія бази Utility Tracker")


def occupied_destination(path: Path) -> Path | None:
    """Return the database file or its first sidecar that already exists."""
    candidates = (Path(f"{path}{suffix}") for suffix in ("", *_SIDECARS))
    return next((candidate for candidate in candidates if os.path.lexists(candidate)), None)


def _require_free_destination(path: Path) -> None:
    if occupied_destination(path) is not None:
        raise BackupError(f"Файл або супутній файл уже існує: {path}")


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def _publish_new(staging: Path, destination: Path) -> None:
    if sys.platform == "win32":
        # Never replaces a file there, and also works on drives without hard links.
        os.rename(staging, destination)
        return
    try:
        os.link(staging, destination)
    except OSError as error:
        if sys.platform != "linux" or error.errno not in (
            errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS, errno.EMLINK,
        ):
            raise
        rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
        if rename is None:
            raise
        _require_free_destination(destination)
        rename.argtypes = (
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
        )
        rename.restype = ctypes.c_int
        at_fdcwd = -100
        rename_noreplace = 1
        if rename(at_fdcwd, os.fsencode(staging), at_fdcwd, os.fsencode(destination),
                  rename_noreplace) != 0:
            error_number = ctypes.get_errno()
            raise OSError(error_number, os.strerror(error_number), destination) from error


def verify_existing_database(
    path: Path, *, cancelled: Callable[[], bool] | None = None,
) -> None:
    with closing(read_only(path)) as connection:
        if cancelled is not None:
            connection.set_progress_handler(cancelled, 1000)
        _verify(connection)
    _check_cancelled(cancelled)


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise BackupError("Копіювання бази скасовано")


def publish_snapshot(
    source: Path, destination: Path, *, before_link: Callable[[Path], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    _check_cancelled(cancelled)
    _require_free_destination(destination)
    if not source.is_file():
        raise BackupError(f"База даних недоступна: {source}")
    with TemporaryDirectory(prefix=".utility-tracker-backup-", dir=destination.parent) as private:
        staging = Path(private) / "snapshot.sqlite3"
        staging.touch(mode=0o600, exist_ok=False)
        deadline = monotonic() + 120

        def check_progress(_status: int, _remaining: int, _total: int) -> None:
            _check_cancelled(cancelled)
            if monotonic() > deadline:
                raise BackupError("Не вдалося завершити копіювання бази вчасно")

        with closing(read_only(source)) as live, closing(sqlite3.connect(staging)) as copy:
            live.backup(copy, pages=64, progress=check_progress, sleep=0.02)
            copy.execute("PRAGMA journal_mode=DELETE")
            if cancelled is not None:
                copy.set_progress_handler(cancelled, 1000)
            _verify(copy)
        # Windows flushes only through a writable handle.
        with staging.open("r+b") as stream:
            os.fsync(stream.fileno())
        _require_free_destination(destination)
        _check_cancelled(cancelled)
        if before_link is not None:
            before_link(staging)
        _publish_new(staging, destination)


def delete_database_file(path: Path) -> None:
    path.unlink()
    for suffix in _SIDECARS:
        Path(f"{path}{suffix}").unlink(missing_ok=True)
