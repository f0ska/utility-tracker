"""Streams and episodes written straight through the metering primitives.

The desktops write them only inside household operations; tests use this store to build
measurement history and to check the primitives themselves.
"""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager

import db_metering
import db_utility_configuration as configuration
from adapters.sqlite_metering import SQLiteMetering
from core.metering import (
    ChannelValue,
    MeasurementStream,
    MonthlyConsumption,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import (
    Household,
    MeteringStorageError,
    StreamSnapshot,
    Supplier,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]


class MeterStore:
    def __init__(self, connection_factory: ConnectionFactory):
        self.connection_factory = connection_factory

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            try:
                conn.execute('BEGIN IMMEDIATE')
                yield conn
                conn.commit()
            except sqlite3.IntegrityError as error:
                conn.rollback()
                raise MeteringStorageError(str(error)) from error
            except Exception:
                conn.rollback()
                raise

    def initialize(self) -> None:
        with self.connection_factory() as conn:
            db_metering.initialize(conn)

    def create_household(self, record: Household) -> None:
        with self._transaction() as conn:
            conn.execute('INSERT INTO metering_households VALUES (?,?,?)', (record.household_id, record.name, record.address))

    def create_supplier(self, record: Supplier) -> None:
        with self._transaction() as conn:
            conn.execute('INSERT INTO metering_suppliers VALUES (?,?)', (record.supplier_id, record.name))

    def create_stream(self, stream: MeasurementStream) -> StreamSnapshot:
        """Add a stream with the metadata that a database upgrade gives an older one."""
        with self._transaction() as conn:
            created = SQLiteMetering._create_stream(conn, stream)
            if configuration.initialized(conn):
                configuration.sync_stream(conn, stream.stream_id)
            return created

    def load_stream(self, stream_id: str) -> StreamSnapshot:
        with self.connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            return SQLiteMetering._load(conn, stream_id)

    def list_streams(self, household_id: str) -> tuple[StreamSnapshot, ...]:
        with self.connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            return tuple(SQLiteMetering._load(conn, identity) for (identity,) in conn.execute(
                'SELECT stream_id FROM metering_streams WHERE household_id=? ORDER BY rowid', (household_id,)))

    def calculate_monthly_consumption(self, stream_id: str, month: str) -> MonthlyConsumption:
        snapshot = self.load_stream(stream_id)
        return calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)

    def install(self, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], *, expected_revision: int) -> StreamSnapshot:
        with self._transaction() as conn:
            return SQLiteMetering._install(conn, stream_id, episode_id, month, values, expected_revision)

    def remove(self, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], *, expected_revision: int) -> StreamSnapshot:
        with self._transaction() as conn:
            return SQLiteMetering._remove(conn, stream_id, episode_id, month, values, expected_revision)

    def save_monthly_reading(self, stream_id: str, episode_id: str, reading: MonthlyReading, *, expected_revision: int) -> StreamSnapshot:
        with self._transaction() as conn:
            return SQLiteMetering._save_monthly_reading(conn, stream_id, episode_id, reading, expected_revision)
