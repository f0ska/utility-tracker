"""Connection-level migration and activation guards for meter streams."""
import sqlite3

from core.metering_records import MeteringStorageError
from db_metering import enabled


def completed_stream_migration(conn: sqlite3.Connection, stream_id: str) -> tuple[str, str] | None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_migration_streams'").fetchone():
        return None
    row = conn.execute(
        'SELECT s.household_id,s.cutover_month FROM household_migration_streams s '
        'JOIN household_migration_runs r USING(migration_id) WHERE s.stream_id=? AND r.completed=1',
        (stream_id,),
    ).fetchone()
    return None if row is None else (row[0], row[1])


def reject_activated(conn: sqlite3.Connection, stream_id: str) -> None:
    if completed_stream_migration(conn, stream_id) is not None:
        raise MeteringStorageError('Migrated stream requires the household workspace')
    if enabled(conn) and conn.execute('SELECT 1 FROM metering_activations WHERE stream_id=?', (stream_id,)).fetchone():
        raise MeteringStorageError('Activated stream requires the trusted operation or period workflow')
