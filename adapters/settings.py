"""Atomic GTK preferences shared across databases and application instances."""

import json
import os
from collections.abc import Callable
from os import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from paths import user_config_dir

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

_THEMES = ("auto", "light", "dark")
_DEFAULT_SCHEDULE = False, 3


class SettingsStore:
    def __init__(self, directory: Path | None = None):
        self._directory = directory if directory is not None else user_config_dir()
        self._path = self._directory / "settings.json"

    def _read(self) -> dict[str, object]:
        try:
            with self._path.open(encoding="utf-8") as stream:
                data = json.load(stream)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data
        except FileNotFoundError:
            return {}
        except ValueError as error:
            raise OSError("Invalid settings file") from error

    def _load(self) -> dict[str, object]:
        try:
            return self._read()
        except OSError:
            return {}

    def _legacy_theme(self) -> str | None:
        try:
            value = (self._directory / "gtk-theme").read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return None
        return value if value in _THEMES else None

    def theme(self) -> str:
        value = self._load().get("theme")
        if isinstance(value, str) and value in _THEMES:
            return value
        return self._legacy_theme() or "auto"

    def schedule(self, context: str) -> tuple[bool, int]:
        schedules = self._load().get("backup_schedules")
        row = schedules.get(context) if isinstance(schedules, dict) else None
        if isinstance(row, dict):
            enabled, retention = row.get("enabled"), row.get("retention")
            if type(enabled) is bool and type(retention) is int and retention > 0:
                return enabled, retention
        return _DEFAULT_SCHEDULE

    def save_theme(self, theme: str) -> None:
        if theme not in _THEMES:
            raise ValueError("Invalid GTK theme")

        def update(data: dict[str, object]) -> None:
            data["theme"] = theme

        self._update(update)

    def save_schedule(self, context: str, enabled: bool, retention: int) -> None:
        if type(enabled) is not bool or type(retention) is not int or retention < 1:
            raise ValueError("Invalid backup schedule")

        def update(data: dict[str, object]) -> None:
            previous = data.get("backup_schedules")
            schedules = previous.copy() if isinstance(previous, dict) else {}
            schedules[context] = {"enabled": enabled, "retention": retention}
            data["backup_schedules"] = schedules

        self._update(update)

    def _update(self, update: Callable[[dict[str, object]], None]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Lock a stable file across replacement of the settings inode.
        with (self._directory / "settings.lock").open("a+b") as lock:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            else:  # pragma: no cover - Windows
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            data = self._read()
            if "theme" not in data and (legacy := self._legacy_theme()) is not None:
                data["theme"] = legacy
            update(data)
            self._publish(data)

    def _publish(self, data: dict[str, object]) -> None:
        with NamedTemporaryFile(dir=self._directory, prefix=".settings-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                replace(temporary, self._path)
            finally:
                temporary.unlink(missing_ok=True)
