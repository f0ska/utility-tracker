"""Persistent GTK backup contexts and switch transactions."""

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

from adapters.settings import SettingsStore
from adapters.sqlite_backup_files import (
    delete_database_file,
    identity,
    occupied_destination,
    publish_snapshot,
    verify_existing_database,
)
from application.backups import (
    BackupContent,
    BackupEntry,
    BackupError,
    BackupView,
    BackupWorkflow,
    OtherProcessError,
)
from application.desktop.household_workflow import kyiv_clock
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    other_process_has_database,
)
from db_backup_registry import (
    DEFAULT_CONTEXT,
    BackupContext,
    FileRecord,
    backup_registry_path,
    read_backup_registry,
)
from db_location import occupied_target_message
from paths import user_data_dir

_OUTDATED = "Список баз змінився. Оновіть його і повторіть дію."


def update_copies_directory(data: Path | None = None) -> Path:
    """Locate the copies made before updates of the program, which the program never removes."""
    return (data if data is not None else Path(user_data_dir())) / "update-backups"


@dataclass(frozen=True)
class BackupSelection:
    path: Path
    context: str
    standalone: bool
    recorded: bool
    identity: tuple[int, int] | None
    reason: str | None = None


def _entry(record: FileRecord) -> BackupEntry:
    device, inode = record["identity"]
    return BackupEntry(
        Path(record["path"]), datetime.fromisoformat(record["date"]),
        record["size"], (device, inode),
    )


def _record(path: Path, physical: Path, now: datetime, *, restored: bool = False) -> FileRecord:
    info = physical.stat()
    return FileRecord(
        path=str(path), date=now.isoformat(), size=info.st_size, restored=restored,
        identity=(info.st_dev, info.st_ino),
    )


def _new_context(path: Path) -> BackupContext:
    return BackupContext(
        selected=str(path), members={}, pending={}, monthly={},
        last_month="",
    )


@contextmanager
def _operation_errors() -> Iterator[None]:
    try:
        yield
    except (OSError, sqlite3.Error, ValueError, DatabaseWriterLockError) as error:
        raise BackupError(f"Не вдалося виконати операцію з базою даних. {error}") from error


class SQLiteBackups:
    """Compose a backup workflow for the database under GTK's writer lock."""

    def __init__(
        self, *, registry: Path | None = None, data_directory: Path | None = None,
        settings: SettingsStore | None = None,
        clock: Callable[[], datetime] = kyiv_clock, lock_directory: Path | None = None,
    ):
        self._registry = registry if registry is not None else backup_registry_path()
        self._data = data_directory if data_directory is not None else Path(user_data_dir())
        self._settings = settings if settings is not None else SettingsStore()
        self._clock = clock
        self._lock_directory = lock_directory

    def launch_guard(self) -> DatabaseWriterLock:
        """Hold across selection and acquisition of the selected database writer lock."""
        return self._lock(self._registry)

    @contextmanager
    def sole_process(self) -> Iterator[DatabaseWriterLock]:
        """Hold the launch guard while no other process has a database open.

        Raise OtherProcessError when one has, or when another process holds the guard.
        """
        guard = self.launch_guard()
        try:
            guard.acquire()
        except DatabaseWriterLockError as error:
            raise OtherProcessError(str(error)) from error
        with guard:
            if other_process_has_database(self._lock_directory):
                raise OtherProcessError("Another UtilityTracker process has a database open")
            yield guard

    def _lock(self, path: Path) -> DatabaseWriterLock:
        return DatabaseWriterLock(path, self._lock_directory)

    def _read(self) -> dict[str, BackupContext]:
        return read_backup_registry(self._registry)

    def _write(self, state: dict[str, BackupContext]) -> None:
        self._registry.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self._registry.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(json.dumps(state, ensure_ascii=False).encode())
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self._registry)
            finally:
                temporary.unlink(missing_ok=True)

    def select(
        self, explicit: Path | None, default_database: Callable[[], str | os.PathLike[str]],
    ) -> BackupSelection:
        state = self._read()
        if explicit is None:
            context = DEFAULT_CONTEXT
            stored = state.get(context)
            path = (
                Path(stored["selected"]) if stored is not None
                else Path(default_database()).expanduser().resolve()
            )
            record = stored["members"].get(stored["selected"]) if stored is not None else None
        else:
            path = explicit.expanduser().resolve()
            context = uuid4().hex
            record = None

        reason = None
        try:
            actual = identity(path)
        except (OSError, ValueError) as error:
            actual = None
            reason = str(error)

        if explicit is not None:
            for key, stored in state.items():
                if key == DEFAULT_CONTEXT:
                    continue
                member = stored["members"].get(str(path))
                if member is not None and (actual is None or _entry(member).identity == actual):
                    context, record = key, member
                    break
            if record is None:
                # Opening the file names the failure of an argument that was never recorded.
                reason = None

        if reason is None and record is not None and (
            path.resolve() != path or _entry(record).identity != actual
        ):
            reason = f"Збережена база даних відсутня або була замінена: {path}"
        return BackupSelection(path, context, explicit is not None, record is not None, actual, reason)

    def relocate_default(self, source: Path | None, target: Path) -> BackupSelection | None:
        """Move the default selection to a verified copy at target, keeping the outgoing file.

        source is the working database when no default context is recorded. Return
        None when there is nothing to relocate. An existing target is never replaced.
        """
        with _operation_errors(), self.launch_guard():
            if source is None and DEFAULT_CONTEXT not in self._read():
                return None
            selection = self.select(None, lambda: source or target)
            if selection.reason is not None:
                raise BackupError(selection.reason)
            if selection.path == target:
                return None
            with self._lock(selection.path):
                if (occupied := occupied_destination(target)) is not None:
                    raise BackupError(occupied_target_message(selection.path, occupied))
                target.parent.mkdir(parents=True, exist_ok=True)
                with self._lock(target) as target_lock:
                    state = self._read()
                    context = self._context(state, selection)
                    candidate = self._publish(state, context["pending"], selection.path, target)
                    target_lock.promote()
                    return self.commit_switch(selection, candidate)

    def _publish(
        self, state: dict[str, BackupContext], inventory: dict[str, FileRecord],
        source: Path, target: Path, *, restored: bool = False, now: datetime | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> BackupEntry:
        """Publish a recorded snapshot while the caller holds the target writer lock."""
        key = str(target)

        def register(staging: Path) -> None:
            inventory[key] = _record(
                target, staging, now if now is not None else self._clock(), restored=restored,
            )
            self._write(state)

        try:
            publish_snapshot(source, target, before_link=register, cancelled=cancelled)
        except Exception:
            if key in inventory and _entry(inventory[key]).identity != identity(target):
                del inventory[key]
                self._write(state)
            raise
        return _entry(inventory[key])

    def bind(
        self, selection: BackupSelection, *, cancelled: Callable[[], bool] | None = None,
    ) -> BackupWorkflow:
        return BackupWorkflow(_BoundBackups(self, selection, cancelled))

    def resolve_candidate(self, selection: BackupSelection, path: Path) -> BackupEntry:
        """Resolve an already prepared or previously committed candidate for a handoff."""
        with _operation_errors():
            context = self._read().get(selection.context)
            canonical = str(path.expanduser().resolve())
            record = None if context is None else (
                context["pending"].get(canonical) or context["members"].get(canonical)
            )
            if record is None or canonical == str(selection.path):
                raise BackupError(_OUTDATED)
            return self._validate_entry(record, _entry(record))

    def commit_switch(self, selection: BackupSelection, candidate: BackupEntry) -> BackupSelection:
        """Commit while composition holds the launch guard and both writer locks."""
        with _operation_errors():
            state = self._read()
            context = self._context(state, selection, recovery=True)
            key = str(candidate.path)
            record = context["pending"].get(key) or context["members"].get(key)
            if candidate.path == selection.path:
                raise BackupError(_OUTDATED)
            self._validate_entry(record, candidate)
            if record is None:  # Narrow the validated record for the registry update.
                raise BackupError(_OUTDATED)
            outgoing = context["members"][str(selection.path)]
            if selection.reason is None and identity(selection.path) == _entry(outgoing).identity:
                context["members"][str(selection.path)] = _record(
                    selection.path, selection.path, self._clock(), restored=outgoing["restored"],
                )
            context["members"][key] = record
            context["pending"].pop(key, None)
            context["selected"] = key
            self._write(state)
            return replace(selection, path=candidate.path, recorded=True, identity=candidate.identity, reason=None)

    def _context(
        self, state: dict[str, BackupContext], selection: BackupSelection, *, recovery: bool = False,
    ) -> BackupContext:
        path = selection.path
        key = str(path)
        context = state.get(selection.context)
        if context is not None:
            if not selection.standalone and key != context["selected"]:
                raise BackupError(_OUTDATED)
            record = context["members"].get(key)
            if record is None:
                raise BackupError(_OUTDATED)
            if (not recovery or selection.reason is None) and (
                path.resolve() != path or _entry(record).identity != identity(path)
            ):
                raise BackupError(_OUTDATED)
            return context

        if selection.recorded or recovery or (
            selection.identity is not None and selection.identity != identity(path)
        ):
            raise BackupError(_OUTDATED)
        if path.resolve() != path:
            raise BackupError(_OUTDATED)
        context = _new_context(path)
        context["members"][key] = _record(path, path, self._clock())
        state[selection.context] = context
        return context

    def _validate_entry(self, record: FileRecord | None, expected: BackupEntry) -> BackupEntry:
        if (
            record is None or _entry(record) != expected
            or expected.path.resolve() != expected.path or identity(expected.path) != expected.identity
        ):
            raise BackupError(_OUTDATED)
        return expected


class _BoundBackups:
    def __init__(
        self, registry: SQLiteBackups, selection: BackupSelection,
        cancelled: Callable[[], bool] | None,
    ):
        self._registry = registry
        self._selection = selection
        self._cancelled = cancelled

    @contextmanager
    def _transaction(self, *, recovery: bool = False, sole_process: bool = False):
        guard = self._registry.sole_process() if sole_process else self._registry.launch_guard()
        with _operation_errors(), guard:
            state = self._registry._read()
            context = self._registry._context(state, self._selection, recovery=recovery)
            yield state, context

    def view(self) -> BackupView:
        with self._transaction(recovery=self._selection.recorded) as (_, context):
            previous = (
                _entry(item) for path, item in context["members"].items()
                if path != str(self._selection.path)
            )
            monthly = (_entry(item) for item in context["monthly"].values())
            return BackupView(
                *self._registry._settings.schedule(self._selection.context),
                tuple(sorted(monthly, key=lambda item: item.date, reverse=True)),
                tuple(sorted(previous, key=lambda item: item.date, reverse=True)),
            )

    def configure(self, enabled: bool, retention: int) -> None:
        with self._transaction() as (state, context):
            self._registry._write(state)
            self._registry._settings.save_schedule(self._selection.context, enabled, retention)
            self._prune(state, context, retention)

    def create_manual(self, path: Path) -> BackupEntry:
        with self._transaction():
            path = path.expanduser()
            if path.is_symlink():
                raise BackupError(f"Файл уже існує: {path}")
            target = path.resolve()
            with self._registry._lock(target):
                publish_snapshot(self._selection.path, target, cancelled=self._cancelled)
            return _entry(_record(target, target, self._registry._clock()))

    def copy_current(self) -> BackupContent:
        with self._transaction():
            source = self._selection.path
            with TemporaryDirectory(prefix=".utility-tracker-backup-", dir=source.parent) as private:
                target = Path(private) / "current.sqlite3"
                now = self._registry._clock()
                publish_snapshot(source, target, cancelled=self._cancelled)
                return BackupContent(target.read_bytes(), now)

    def create_update_copy(self, version: str) -> Path:
        with self._transaction(sole_process=True):
            directory = update_copies_directory(self._registry._data)
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            target = directory / f"{version}-{self._registry._clock():%Y-%m-%d-%H%M%S}.sqlite3"
            publish_snapshot(self._selection.path, target, cancelled=self._cancelled)
            return target

    def prepare_restore(self, source: Path | BackupEntry | BackupContent) -> BackupEntry:
        with self._transaction() as (state, context), ExitStack() as temporary:
            outgoing = self._selection.path
            if isinstance(source, BackupContent):
                path = Path(temporary.enter_context(TemporaryDirectory(
                    prefix=".utility-tracker-backup-", dir=outgoing.parent,
                ))) / "downloaded.sqlite3"
                path.touch(mode=0o600)
                path.write_bytes(source.content)
            elif isinstance(source, BackupEntry):
                path = self._registry._validate_entry(
                    context["monthly"].get(str(source.path)), source,
                ).path
            else:
                path = source.expanduser().resolve()
            target = outgoing.with_name(f"{outgoing.stem}.restored-{uuid4().hex}.sqlite3")
            return self._publish(state, context["pending"], path, target, restored=True)

    def prepare_switch(self, entry: BackupEntry) -> BackupEntry:
        with self._transaction(recovery=self._selection.recorded) as (_, context):
            if entry.path == self._selection.path:
                raise BackupError(_OUTDATED)
            with self._registry._lock(entry.path):
                candidate = self._registry._validate_entry(context["members"].get(str(entry.path)), entry)
                verify_existing_database(candidate.path, cancelled=self._cancelled)
                return candidate

    def delete(self, entry: BackupEntry) -> None:
        with self._transaction() as (state, context):
            key = str(entry.path)
            with self._registry._lock(entry.path):
                self._registry._validate_entry(context["members"].get(key), entry)
                self._require_inactive(state, entry)
                delete_database_file(entry.path)
                del context["members"][key]
                if context["selected"] == key:
                    context["selected"] = str(self._selection.path)
                self._registry._write(state)

    def _require_inactive(self, state: dict[str, BackupContext], entry: BackupEntry) -> None:
        default = state.get(DEFAULT_CONTEXT)
        default_path = Path(default["selected"]) if default is not None else None
        if entry.path == self._selection.path or (
            default_path is not None
            and (entry.path == default_path or entry.identity == identity(default_path))
        ):
            raise BackupError("Активну базу даних видалити неможливо")

    def _publish(
        self, state: dict[str, BackupContext], inventory: dict[str, FileRecord],
        source: Path, target: Path, *, restored: bool = False, now: datetime | None = None,
    ) -> BackupEntry:
        with self._registry._lock(target):
            return self._registry._publish(
                state, inventory, source, target, restored=restored, now=now, cancelled=self._cancelled,
            )

    def run_monthly(self) -> BackupEntry | None:
        with self._transaction() as (state, context):
            enabled, retention = self._registry._settings.schedule(self._selection.context)
            if not enabled:
                return None
            now = self._registry._clock()
            month = now.strftime("%Y-%m")
            if month <= context["last_month"]:
                self._prune(state, context, retention)
                return None
            # A process may have stopped after publication and before recording the month.
            for record in context["monthly"].values():
                entry = _entry(record)
                if entry.date.strftime("%Y-%m") == month and identity(entry.path) == entry.identity:
                    context["last_month"] = month
                    self._registry._write(state)
                    self._prune(state, context, retention)
                    return None
            subdirectory = Path("monthly-backups") / self._selection.context
            try:
                directory = (self._registry._data / subdirectory).resolve()
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                with NamedTemporaryFile(dir=directory):
                    pass
            except OSError:
                directory = (self._registry._registry.parent / subdirectory).resolve()
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            target = directory / f"{month}-{uuid4().hex}.sqlite3"
            entry = self._publish(state, context["monthly"], self._selection.path, target, now=now)
            context["last_month"] = month
            self._registry._write(state)
            self._prune(state, context, retention)
            return entry

    def _prune(self, state: dict[str, BackupContext], context: BackupContext, retention: int) -> None:
        inventory = context["monthly"]
        rows = sorted((_entry(record) for record in inventory.values()), key=lambda row: row.date, reverse=True)
        verified = []
        for entry in rows:
            if identity(entry.path) != entry.identity:
                del inventory[str(entry.path)]
                self._registry._write(state)
            else:
                verified.append(entry)
        for entry in verified[retention:]:
            with self._registry._lock(entry.path):
                self._registry._validate_entry(inventory.get(str(entry.path)), entry)
                self._require_inactive(state, entry)
                delete_database_file(entry.path)
                del inventory[str(entry.path)]
                self._registry._write(state)
