"""Narrow production persistence adapter for initial configuration."""
import os
import sqlite3
import tempfile
import warnings
from datetime import datetime
from pathlib import Path

import db


class OnboardingPersistenceError(RuntimeError):
    pass


class OnboardingCleanupWarning(RuntimeWarning):
    """Publication succeeded but its restrictive staging file remains."""


class SQLiteInitialConfiguration:
    def __init__(
        self, target: str | os.PathLike[str], init_database=db.init_db,
        after_configuration=None, link=os.link, unlink=os.unlink, chmod=os.chmod,
        now: datetime | None = None,
    ):
        self.target = Path(target)
        self._init_database = init_database
        self._after_configuration = after_configuration
        self._link = link
        self._unlink = unlink
        self._chmod = chmod
        self._now = now

    def complete(self, selected_keys, accounts, registry):
        if os.path.lexists(self.target):
            raise OnboardingPersistenceError("База даних вже існує")
        try:
            self.target.parent.mkdir(parents=True, exist_ok=True)
            fd, staging_text = tempfile.mkstemp(prefix=f".{self.target.name}.onboarding-", suffix=".sqlite", dir=self.target.parent)
        except OSError as error:
            raise OnboardingPersistenceError("Не вдалося створити тимчасову базу") from error
        staging = Path(staging_text)
        published = False
        try:
            os.close(fd)
            self._chmod(staging, 0o600)
            if self._now is None:
                self._init_database(staging)
            else:
                self._init_database(staging, now=self._now)
            with sqlite3.connect(staging) as conn:
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("BEGIN IMMEDIATE")
                completed = conn.execute("SELECT value FROM normalized_state WHERE key = 'initial_configuration'").fetchone()
                if completed:
                    raise OnboardingPersistenceError("Початкове налаштування вже завершено")
                keys = set(selected_keys)
                conn.execute("UPDATE utility_services SET active = 0")
                conn.executemany("UPDATE utility_services SET active = 1 WHERE key = ?", ((key,) for key in keys))
                for preset in registry.all():
                    conn.execute("UPDATE utility_services SET account_number = ? WHERE account_key = ?", (accounts.get(preset.account_key, ""), preset.account_key))
                    if preset.key in keys:
                        conn.execute("INSERT INTO normalized_state(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (f"preset_version:{preset.key}", str(preset.version)))
                conn.execute("INSERT INTO normalized_state(key, value) VALUES ('initial_configuration', 'completed')")
                conn.execute("INSERT INTO normalized_state(key, value) VALUES ('database_origin', 'initial_configuration')")
                if self._after_configuration is not None:
                    self._after_configuration(conn)
                conn.commit()
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise OnboardingPersistenceError("Перевірка цілісності бази не пройшла")
            # link is no-clobber and the publication linearization point.
            try:
                self._link(staging, self.target)
            except FileExistsError as error:
                raise OnboardingPersistenceError("База даних вже існує") from error
            except OSError as error:
                raise OnboardingPersistenceError("Не вдалося опублікувати базу") from error
            published = True
            try:
                self._unlink(staging)
            except OSError:
                warnings.warn(
                    "Initial configuration was published; temporary staging cleanup failed",
                    OnboardingCleanupWarning,
                )
            return self.target
        except OnboardingPersistenceError:
            raise
        except (OSError, sqlite3.Error, RuntimeError) as error:
            raise OnboardingPersistenceError("Не вдалося завершити початкове налаштування") from error
        finally:
            if not published:
                cleanup_error = None
                for candidate in (staging, Path(f"{staging}-wal"), Path(f"{staging}-shm")):
                    try:
                        self._unlink(candidate)
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        cleanup_error = error
                if cleanup_error is not None:
                    raise OnboardingPersistenceError(
                        "Не вдалося прибрати тимчасову базу"
                    ) from cleanup_error
