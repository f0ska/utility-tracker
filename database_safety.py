import ctypes
import errno
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import TracebackType
from typing import BinaryIO
from urllib.parse import quote

from db_backup_registry import registered_production_paths
from paths import user_state_dir

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

# Windows denies reading a locked byte, so lock one far beyond the lock file's content.
_WINDOWS_LOCK_OFFSET = 1 << 30


class DatabaseWriterLockError(RuntimeError):
    pass


def _default_lock_directory() -> Path:
    return Path(user_state_dir()) / "locks"


def _windows_lock(descriptor: int, mode: str) -> None:
    position = os.lseek(descriptor, 0, os.SEEK_CUR)
    os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
    try:
        # typeshed declares these members for Windows only.
        getattr(msvcrt, "locking")(descriptor, getattr(msvcrt, mode), 1)
    finally:
        os.lseek(descriptor, position, os.SEEK_SET)


def _try_lock(descriptor: int) -> bool:
    """Lock an open file until it is unlocked or closed; return False if another handle has it."""
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            _windows_lock(descriptor, "LK_NBLCK")
    except BlockingIOError:
        return False
    except OSError as error:
        # msvcrt reports a byte locked elsewhere as EACCES.
        if fcntl is None and error.errno == errno.EACCES:
            return False
        raise
    return True


def _unlock(descriptor: int) -> None:
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:
        _windows_lock(descriptor, "LK_UNLCK")


class DatabaseWriterLock:
    """Process-lifetime advisory lock for one writable database inode."""

    def __init__(
        self,
        database: str | os.PathLike[str],
        lock_directory: str | os.PathLike[str] | None = None,
    ):
        self._database = Path(database).resolve()
        self._lock_directory = Path(
            lock_directory
            if lock_directory is not None
            else _default_lock_directory()
        )
        self._path_handle = None
        self._inode_handle = None

    @property
    def lock_path(self) -> Path:
        identity = self._database_identity()
        digest = hashlib.sha256(identity.encode()).hexdigest()[:24]
        return self._lock_directory / f"database-{digest}.lock"

    @property
    def path_lock_path(self) -> Path:
        identity = self._path_identity()
        digest = hashlib.sha256(identity.encode()).hexdigest()[:24]
        return self._lock_directory / f"database-{digest}.lock"

    def acquire(self) -> None:
        if self._path_handle is not None:
            return
        if fcntl is None and msvcrt is None:
            raise DatabaseWriterLockError(
                "Database writer locking is not supported on this platform"
            )
        self._lock_directory.mkdir(parents=True, exist_ok=True)
        self._path_handle = self._acquire_lock(self.path_lock_path)
        if self._database.exists():
            try:
                self._inode_handle = self._acquire_lock(self.lock_path)
            except Exception:
                self._release_handle(self._path_handle)
                self._path_handle = None
                raise

    def _acquire_lock(self, lock_path: Path):
        handle = lock_path.open("a+", encoding="utf-8")
        try:
            locked = _try_lock(handle.fileno())
        except OSError:
            handle.close()
            raise
        if not locked:
            handle.close()
            raise DatabaseWriterLockError(
                "Database is already open by another UtilityTracker process"
            )
        handle.seek(0)
        handle.truncate()
        json.dump({"pid": os.getpid(), "database": str(self._database)}, handle)
        handle.flush()
        return handle

    @staticmethod
    def _release_handle(handle) -> None:
        _unlock(handle.fileno())
        handle.close()

    def release(self) -> None:
        inode, path = self._inode_handle, self._path_handle
        self._inode_handle = None
        self._path_handle = None
        if inode is not None:
            self._release_handle(inode)
        if path is not None:
            self._release_handle(path)

    def promote(self) -> None:
        """Also lock the inode identity after an atomically-created target appears."""
        if self._path_handle is None or self._inode_handle is not None:
            return
        self._inode_handle = self._acquire_lock(self.lock_path)

    def _path_identity(self) -> str:
        # Unchanged on POSIX; Windows paths of an absent file may differ in case only.
        return f"path:{os.path.normcase(self._database)}"

    def _database_identity(self) -> str:
        try:
            stat = self._database.stat()
        except FileNotFoundError:
            return self._path_identity()
        return f"inode:{stat.st_dev}:{stat.st_ino}"

    def __enter__(self) -> "DatabaseWriterLock":
        self.acquire()
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exception_type, exception, traceback
        self.release()


def other_process_has_database(lock_directory: Path | None = None) -> bool:
    """Whether another process holds the lock of any database.

    The caller holds the launch guard. Every start takes it before the lock of its database, so no
    lock changes meanwhile and each held one names its process. A file that an ended process left
    behind is not locked; one that is locked and unreadable counts.
    """
    directory = lock_directory if lock_directory is not None else _default_lock_directory()
    for path in directory.glob("database-*.lock"):
        with path.open("r+b") as handle:
            if _try_lock(handle.fileno()):
                _unlock(handle.fileno())
            elif _lock_owner(handle) != os.getpid():
                return True
    return False


def _lock_owner(handle: BinaryIO) -> int | None:
    try:
        return json.load(handle)["pid"]
    except (OSError, ValueError, LookupError, TypeError):
        return None


def publish_new_file(staging: Path, destination: Path) -> None:
    """Give a complete file its final name in the same directory tree, never replacing a file there.

    The staging name can remain.
    """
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


def create_verified_database_backup_canonical(
    source_path: Path,
    destination_path: Path,
) -> Path:
    """Backup paths already canonicalized by a preceding safety validation."""
    if not source_path.is_file():
        raise ValueError("Backup source must be an existing database file")
    if destination_path.exists() or destination_path.is_symlink():
        raise ValueError("Preview database destination already exists")
    destination_path.parent.mkdir(parents=True, exist_ok=True)

    temporary = destination_path.with_name(f".{destination_path.name}.tmp")
    restore = destination_path.with_name(f".{destination_path.name}.restore")
    if temporary.exists() or temporary.is_symlink() or restore.exists() or restore.is_symlink():
        raise ValueError("Preview backup temporary path already exists")
    try:
        # Windows neither links nor deletes a file that a connection still holds.
        with (
            closing(sqlite3.connect(f"file:{quote(str(source_path))}?mode=ro", uri=True)) as source_db,
            closing(sqlite3.connect(temporary)) as backup_db,
        ):
            source_db.backup(backup_db)
            verify_database(backup_db)
        with (
            closing(sqlite3.connect(temporary)) as backup_db,
            closing(sqlite3.connect(restore)) as restored_db,
        ):
            backup_db.backup(restored_db)
            verify_database(restored_db)
            if tuple(backup_db.iterdump()) != tuple(restored_db.iterdump()):
                raise ValueError("SQLite backup restore content differs")
        try:
            publish_new_file(temporary, destination_path)
        except FileExistsError as error:
            raise ValueError(
                "Preview database destination already exists"
            ) from error
    finally:
        temporary.unlink(missing_ok=True)
        restore.unlink(missing_ok=True)
    return destination_path


def validate_preview_database_paths(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    protected_paths: tuple[Path, ...],
) -> tuple[Path, Path]:
    """Reject preview backup paths that could alter the working database or a restored one."""
    if Path(destination).expanduser().is_symlink():
        raise ValueError("Preview destination aliases another path")
    source_path = Path(source).expanduser().resolve()
    destination_path = Path(destination).expanduser().resolve()
    protected = {path.expanduser().resolve() for path in (*protected_paths, *registered_production_paths())}
    if any(
        candidate == path or (candidate.exists() and path.exists() and candidate.samefile(path))
        for candidate in (source_path, destination_path) for path in protected
    ):
        raise ValueError("Preview paths cannot use a production database location")
    if source_path == destination_path or (
        source_path.exists() and destination_path.exists() and source_path.samefile(destination_path)
    ):
        raise ValueError("Preview source and destination must be distinct")
    return source_path, destination_path


def verify_database(connection: sqlite3.Connection) -> None:
    result = connection.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise ValueError("SQLite backup failed integrity verification")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite backup failed foreign key verification")
