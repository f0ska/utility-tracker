"""Connection-level ownership checks for legacy and migrated meter streams."""
import sqlite3

from adapters.sqlite_metering import SQLiteMetering


def migrated_stream_owned(conn: sqlite3.Connection, household_id: str, stream_id: str) -> bool:
    return conn.execute('SELECT 1 FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.stream_id=? AND s.household_id=? AND r.completed=1', (stream_id, household_id)).fetchone() is not None


def assert_household_stream(conn: sqlite3.Connection, household_id: str, stream_id: str) -> None:
    if not migrated_stream_owned(conn, household_id, stream_id):
        SQLiteMetering._reject_activated(conn, stream_id)
