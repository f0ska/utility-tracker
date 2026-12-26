"""Creation of the working database at the first launch."""
import os
import sqlite3
import tempfile
import warnings
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import db
import db_households
import db_metering


class OnboardingPersistenceError(RuntimeError):
    pass


class OnboardingCleanupWarning(RuntimeWarning):
    """Publication succeeded but its restrictive staging file remains."""


class SQLiteCatalogueInitialConfiguration:
    """Publish an empty catalogue database without replacing an existing file."""

    def __init__(
        self, target: str | os.PathLike[str], *, now: datetime | None = None,
        link: Callable[[Path, Path], None] = os.link,
    ):
        self.target = Path(target)
        self._now = now
        self._link = link

    def complete(self) -> Path:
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
            os.chmod(staging, 0o600)
            self._initialize(staging)
            # link is no-clobber and the publication linearization point.
            try:
                self._link(staging, self.target)
            except FileExistsError as error:
                raise OnboardingPersistenceError("База даних вже існує") from error
            except OSError as error:
                raise OnboardingPersistenceError("Не вдалося опублікувати базу") from error
            published = True
            try:
                os.unlink(staging)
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
                        os.unlink(candidate)
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        cleanup_error = error
                if cleanup_error is not None:
                    raise OnboardingPersistenceError(
                        "Не вдалося прибрати тимчасову базу"
                    ) from cleanup_error

    def _initialize(self, staging: Path) -> None:
        db.init_db(staging, now=self._now, catalogue_only=True)
        with db.get_connection(staging) as conn:
            db_metering.initialize(conn)
            db_households.initialize(conn)
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise OnboardingPersistenceError('Перевірка цілісності бази не пройшла')
