"""Connection lifetime and transaction policy for household persistence."""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date

import db
from core.households import (
    HouseholdError,
)


class HouseholdTransactions:
    def __init__(self, connection_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = db.get_connection,
                 *, desktop_clock: Callable[[], date] | None = None):
        self.connection_factory = connection_factory
        self._desktop_clock = desktop_clock

    def initialize(self) -> None:
        import db_households
        with self.connection_factory() as conn:
            db_households.initialize(conn)

    def _before_write(self, conn: sqlite3.Connection) -> object:
        pass

    def _before_commit(self, conn: sqlite3.Connection, write_state: object) -> None:
        pass

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self.connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            try:
                conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                write_state = self._before_write(conn) if write else None
                yield conn
                if write:
                    self._before_commit(conn, write_state)
                conn.commit()
            except sqlite3.IntegrityError as error:
                conn.rollback()
                raise HouseholdError(str(error)) from error
            except Exception:
                conn.rollback()
                raise
