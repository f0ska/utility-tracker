"""Offline household migration rehearsal; never publishes a database."""
import argparse
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import db_households
from adapters.household_migration import apply, inventory, preview
from core.household_migration import MigrationError, parse_manifest
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
    validate_preview_database_paths,
)
from paths import legacy_database_candidates, packaged_qt_database_path


def protected_database_paths() -> tuple[Path, ...]:
    return (*legacy_database_candidates(), packaged_qt_database_path())


@contextmanager
def prepare_copy(source: Path, destination: Path, *, rebuild_household_target: bool = False) -> Iterator[sqlite3.Connection]:
    """Own the isolated copy's writer lock and connection for the entire operation."""
    source, destination = validate_preview_database_paths(
        source, destination, protected_database_paths()
    )
    with DatabaseWriterLock(destination) as lock:
        create_verified_database_backup_canonical(source, destination)
        lock.promote()
        connection = sqlite3.connect(destination)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            for table, version in (('schema_migrations', 21), ('metering_schema_versions', 2)):
                versions = tuple(row[0] for row in connection.execute(f'SELECT version FROM {table}'))
                if not versions or max(versions) != version:
                    raise MigrationError(f'Unsupported source version: {table}')
            authority = connection.execute(
                "SELECT value FROM normalized_state WHERE key='authoritative'"
            ).fetchone()
            if authority is None or authority[0] != '1':
                raise MigrationError('Source normalized state is not authoritative')
            if rebuild_household_target:
                from adapters.household_target_rebuild import rebuild
                rebuild(connection)
            else:
                db_households.initialize(connection)
            yield connection
        finally:
            connection.close()


def run(command: str, source: Path, destination: Path, manifest_path: Path | None = None,
        expected_path: Path | None = None, *, rebuild_household_target: bool = False) -> dict:
    """Inventory, preview or apply on a newly created destination only."""
    with prepare_copy(source, destination, rebuild_household_target=rebuild_household_target) as connection:
        if command == 'inventory':
            return asdict(inventory(connection))
        if manifest_path is None:
            raise ValueError('A manifest is required')
        manifest = parse_manifest(json.loads(manifest_path.read_text(encoding='utf-8')))
        prepared = preview(connection, manifest)
        payload = json.loads(json.dumps(asdict(prepared)))
        if command == 'preview':
            return payload
        if command != 'rehearse' or expected_path is None:
            raise ValueError('Rehearsal requires a saved preview')
        if payload != json.loads(expected_path.read_text(encoding='utf-8')):
            raise MigrationError('Stale preview: source, mapping or target preconditions changed')
        result = apply(connection, manifest, prepared)
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise MigrationError('Rehearsal integrity check failed')
        if connection.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise MigrationError('Rehearsal foreign key check failed')
        return asdict(result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('inventory', 'preview', 'rehearse'))
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--expected-preview', type=Path)
    parser.add_argument('--rebuild-household-target', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = run(args.command, args.source, args.destination, args.manifest, args.expected_preview,
                     rebuild_household_target=args.rebuild_household_target)
    except (ValueError, sqlite3.Error, OSError, MigrationError, DatabaseWriterLockError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
