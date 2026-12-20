"""Connection-level ownership checks for legacy and migrated meter streams."""
import sqlite3

from adapters.metering_authority import completed_stream_migration, reject_activated


def migrated_stream_owned(conn: sqlite3.Connection, household_id: str, stream_id: str) -> bool:
    migration = completed_stream_migration(conn, stream_id)
    return migration is not None and household_id == migration[0]


def assert_household_stream(conn: sqlite3.Connection, household_id: str, stream_id: str) -> None:
    if not migrated_stream_owned(conn, household_id, stream_id):
        reject_activated(conn, stream_id)
