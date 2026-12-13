"""Reconstruct an isolated legacy database from a completed migration archive."""
import json
import math
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import db
import db_households
import db_metering
import paths
from adapters.household_migration.encoding import encode_json
from adapters.household_migration.rows import (
    quote_identifier,
    read_rows,
    schema_version,
    table_payload,
)
from adapters.household_migration.schema import supported_upgraded_services_schema
from adapters.household_migration.source_inventory import inventory
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.provider_availability import list_cutoffs
from adapters.sqlite_account_ledger import read_source_account_ledger
from adapters.sqlite_metering import SQLiteMetering
from core.household_migration.encoding import (
    canonical_digest,
    canonical_value,
    unique_json_object,
)
from core.household_migration.families import (
    MIGRATION_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    family_disposition,
)
from core.household_migration.manifest import mapping_digest, parse_manifest
from core.household_migration.records import MigrationError
from core.household_migration.schema import schema_equal
from database_safety import DatabaseWriterLock


def _decode(value):
    if not isinstance(value, list) or not value or not isinstance(value[0], str):
        raise MigrationError('Invalid typed archive value')
    tag = value[0]
    try:
        if tag == 'null' and len(value) == 1:
            result = None
        elif tag == 'int' and len(value) == 2 and isinstance(value[1], str):
            result = int(value[1])
        elif tag == 'float' and len(value) == 2 and isinstance(value[1], str):
            result = float.fromhex(value[1])
            if not math.isfinite(result):
                raise ValueError('nonfinite')
        elif tag == 'text' and len(value) == 2 and isinstance(value[1], str):
            result = value[1]
        elif tag == 'blob' and len(value) == 2 and isinstance(value[1], str):
            result = bytes.fromhex(value[1])
        else:
            raise ValueError('unsupported tag')
    except (ValueError, OverflowError) as error:
        raise MigrationError('Invalid typed archive scalar') from error
    if canonical_value(result) != value:
        raise MigrationError('Noncanonical typed archive scalar')
    return result


def _sequence(raw):
    try:
        value = json.loads(raw)
        if not isinstance(value, list) or len(value) != 2 or value[0] != 'sequence' or not isinstance(value[1], list):
            raise ValueError('invalid sequence')
        decoded = tuple(_decode(item) for item in value[1])
        if encode_json(canonical_value(decoded)) != raw:
            raise ValueError('noncanonical sequence')
        return decoded
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise MigrationError('Malformed archive sequence') from error


def _facts(conn):
    result = []
    for name in sorted(SOURCE_FAMILIES):
        pk, rows = read_rows(conn, name)
        result.append((name, pk, table_payload(rows)))
    return tuple(result)


def _recover(source, destination, target_lock):
    uri = 'file:' + quote(str(source), safe='/') + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as original:
        original.row_factory = sqlite3.Row
        original.execute('PRAGMA foreign_keys=ON')
        original.execute('BEGIN')
        source_inventory = inventory(original)
        supported = dict(source_inventory.supported_schema)
        upgraded = supported_upgraded_services_schema()
        service_table = next(table for table in source_inventory.tables if table.name == 'utility_services')
        if schema_equal(service_table.schema, upgraded):
            supported['utility_services'] = upgraded
        for table in source_inventory.tables:
            if not schema_equal(table.schema, supported[table.name]):
                raise MigrationError('Unsupported schema: ' + table.name)
        if ((source_inventory.normalized_version, source_inventory.metering_version) != (21, 2)
                or source_inventory.household_version not in (1, 2)
                or not source_inventory.normalized_authoritative):
            raise MigrationError('Unsupported source versions or authority')
        runs = original.execute('SELECT * FROM household_migration_runs').fetchall()
        if len(runs) != 1 or runs[0]['completed'] != 1:
            raise MigrationError('Expected exactly one completed migration')
        run = runs[0]
        try:
            result = json.loads(run['reconciliation'], object_pairs_hook=unique_json_object)
            manifest = parse_manifest(result['manifest'])
            if (manifest.migration_id != run['migration_id'] or manifest.source_digest != run['source_digest']
                    or manifest.cutover_month != run['cutover_month'] or manifest.version != run['manifest_version']
                    or mapping_digest(manifest) != run['mapping_digest']
                    or result['migration_id'] != run['migration_id'] or result['source_digest'] != run['source_digest']
                    or result['mapping_digest'] != run['mapping_digest'] or result['completed'] is not True):
                raise ValueError('identity')
            if set(result) != {'manifest', 'migration_id', 'source_digest', 'mapping_digest', 'inventory', 'identity_count', 'completed'}:
                raise ValueError('result fields')
            if type(result['identity_count']) is not int or result['identity_count'] != original.execute('SELECT count(*) FROM household_migration_keys').fetchone()[0]:
                raise ValueError('identity count')
            accounting = result['inventory']
            if not isinstance(accounting, list) or len(accounting) != len(SOURCE_FAMILIES):
                raise ValueError('families')
            families = {item['family']: item for item in accounting}
            if len(families) != len(accounting) or set(families) != set(SOURCE_FAMILIES):
                raise ValueError('families')
            for name, entry in families.items():
                if (set(entry) != {'family', 'source_count', 'source_digest', 'disposition', 'target_count', 'retained_count', 'unexplained_count'}
                        or entry['disposition'] != family_disposition(name)
                        or any(type(entry[field]) is not int or entry[field] < 0 for field in ('source_count', 'target_count', 'retained_count', 'unexplained_count'))
                        or entry['unexplained_count'] != 0):
                    raise ValueError('family accounting')
        except (TypeError, ValueError, KeyError) as error:
            raise MigrationError('Malformed migration reconciliation') from error
        archive = {name: [] for name in SOURCE_FAMILIES}
        for row in original.execute('SELECT * FROM household_migration_source_rows'):
            if row['migration_id'] != run['migration_id'] or row['source_table'] not in archive:
                raise MigrationError('Unexpected archive identity')
            archive[row['source_table']].append((_sequence(row['source_pk']), _sequence(row['payload'])))
        with tempfile.TemporaryDirectory(prefix='.legacy-recovery-', dir=destination.parent) as directory:
            staged = Path(directory) / 'recovered.sqlite3'
            with closing(sqlite3.connect(staged)) as recovered:
                recovered.row_factory = sqlite3.Row
                recovered.execute('PRAGMA foreign_keys=OFF')
                for name in SOURCE_FAMILIES + TARGET_FAMILIES + MIGRATION_FAMILIES:
                    recovered.execute(supported[name].table_definition)
                recovered.execute('BEGIN')
                for name in SOURCE_FAMILIES:
                    schema = supported[name]
                    columns = [col[0] for col in schema.columns]
                    pk = tuple(col[0] for col in sorted(schema.columns, key=lambda col: col[4]) if col[4])
                    seen = set()
                    rows = archive[name]
                    if not pk:
                        rows.sort(key=lambda item: item[0])
                    for index, (identity, payload) in enumerate(rows):
                        if len(payload) != len(columns) or identity in seen:
                            raise MigrationError('Invalid archive identity or arity: ' + name)
                        seen.add(identity)
                        expected = tuple(payload[columns.index(col)] for col in pk) if pk else (index,)
                        if canonical_value(identity) != canonical_value(expected):
                            raise MigrationError('Archive primary key mismatch: ' + name)
                        recovered.execute('INSERT INTO ' + quote_identifier(name) + ' VALUES (' + ','.join('?' for _ in columns) + ')', payload)
                    _, loaded = read_rows(recovered, name)
                    entry = families[name]
                    if entry['source_count'] != len(rows) or entry['retained_count'] != len(rows) or entry['source_digest'] != canonical_digest(table_payload(loaded)):
                        raise MigrationError('Archive family digest mismatch: ' + name)
                if (schema_version(recovered, 'metering_schema_versions') != 2
                        or schema_version(recovered, 'household_schema_versions') != source_inventory.household_version
                        or max((r[0] for r in recovered.execute('SELECT version FROM schema_migrations')), default=0) != 21
                        or dict(recovered.execute('SELECT key,value FROM normalized_state')).get('authoritative') != '1'):
                    raise MigrationError('Unsupported archived versions or authority')
                maximum = recovered.execute('SELECT max(id) FROM readings').fetchone()[0]
                sequence = recovered.execute("SELECT seq FROM sqlite_sequence WHERE name='readings'").fetchone()
                if maximum is not None and (sequence is None or sequence[0] < maximum):
                    raise MigrationError('Restored readings sequence can collide')
                facts = _facts(recovered)
                if canonical_digest(facts) != run['source_digest']:
                    raise MigrationError('Archive source digest mismatch')
                for name in SOURCE_FAMILIES + TARGET_FAMILIES + MIGRATION_FAMILIES:
                    for sql in supported[name].indexes + supported[name].guards:
                        recovered.execute(sql)
                recovered.commit()
                recovered.execute('PRAGMA foreign_keys=ON')
                if recovered.execute('PRAGMA foreign_key_check').fetchone():
                    raise MigrationError('Restored foreign key failure')
            db.init_db(staged)
            with closing(sqlite3.connect(staged)) as recovered:
                recovered.row_factory = sqlite3.Row
                db_metering.initialize(recovered)
                db_households.initialize(recovered)
                if list_cutoffs(recovered):
                    raise MigrationError('Derived provider availability was retained in legacy recovery')
                if _facts(recovered) != facts:
                    raise MigrationError('Initialization changed archived facts')
                if recovered.execute(
                    'SELECT 1 FROM household_workspace_state WHERE household_id IS NOT NULL'
                ).fetchone():
                    raise MigrationError('Restored database has a selected household')
                for row in recovered.execute('SELECT stream_id FROM metering_streams'):
                    SQLiteMetering._load(recovered, row[0])
                reader = NormalizedPeriodReader(db.connection_factory(staged))
                for row in recovered.execute('SELECT period,service_key FROM charges'):
                    if reader.get_utility_details(*row) is None:
                        raise MigrationError('Restored charge details unavailable')
                for row in recovered.execute('SELECT service_name FROM accounts'):
                    read_source_account_ledger(recovered, row[0])
                if recovered.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or recovered.execute('PRAGMA foreign_key_check').fetchone():
                    raise MigrationError('Restored database integrity failure')
                for name in ('household_write_scope', 'metering_write_scope'):
                    if recovered.execute('SELECT 1 FROM ' + name).fetchone():
                        raise MigrationError('Persisted write scope')
            os.link(staged, destination)
            try:
                target_lock.promote()
            except Exception as error:
                raise MigrationError(f'Published database retained at {destination}: {error}') from error
        return {'destination': str(destination), 'migration_id': run['migration_id'],
                'cutover_month': run['cutover_month'], 'families': {name: len(rows) for name, rows in archive.items()}}


def recover_legacy_database(source: Path, destination: Path) -> dict:
    source = Path(source).expanduser().resolve(strict=True)
    requested = Path(destination).expanduser()
    if requested.is_symlink():
        raise ValueError('Destination is a symlink')
    destination = requested.resolve()
    protected = (*paths.legacy_database_candidates(), paths.packaged_qt_database_path())
    if destination == source or destination in {Path(p).expanduser().resolve() for p in protected}:
        raise ValueError('Destination must be distinct and not a production database')
    if os.path.lexists(requested):
        raise ValueError('Destination already exists')
    if not source.is_file() or not destination.parent.is_dir():
        raise ValueError('Source must be a file and destination parent must exist')
    with DatabaseWriterLock(source), DatabaseWriterLock(destination) as lock:
        if os.path.lexists(destination):
            raise ValueError('Destination already exists')
        return _recover(source, destination, lock)
