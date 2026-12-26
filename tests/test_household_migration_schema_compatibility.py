"""Independent historical-layout recognition, rejection and preservation oracles."""
import hashlib
import json
import sqlite3
import tempfile
from collections import Counter
from dataclasses import replace

import db_households
from adapters.household_migration import apply, inventory, preview
from core.household_migration import (
    MIGRATION_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
    MigrationError,
)
from core.household_migration.families import OPTIONAL_TARGET_FAMILIES
from tests.test_household_migration import MigrationFixture


def database_content(connection):
    """The schema and every row; since Python 3.14 iterdump refuses a foreign key without a matching parent key."""
    schema = connection.execute('SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name').fetchall()
    # Text of the values keeps an integer apart from an equal real number.
    return [tuple(entry) for entry in schema], {
        name: [repr(tuple(row)) for row in connection.execute(f'SELECT * FROM "{name}"')]
        for kind, name, *_ in schema if kind == 'table'
    }


PREDECESSOR = """CREATE TABLE utility_services (
            key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            billing_mode TEXT NOT NULL CHECK (billing_mode IN ('calculated', 'billed_only')),
            catalog_mode TEXT NOT NULL DEFAULT 'fixed' CHECK (catalog_mode IN ('metered', 'fixed', 'billed_only')),
            account_number TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            reading_caption TEXT NOT NULL DEFAULT '',
            empty_description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        )"""
OBLIGATION = "obligation_basis TEXT NOT NULL DEFAULT 'billed' CHECK (obligation_basis IN ('calculated', 'billed'))"
READING = "reading_account_key TEXT NOT NULL DEFAULT ''"
HISTORICAL_COLUMNS = ('key', 'title', 'billing_mode', 'catalog_mode', 'account_number', 'account_key', 'reading_caption', 'empty_description', 'sort_order', 'active', 'obligation_basis', 'reading_account_key')


def typed(value):
    """Independent fixed canonical-format oracle, including physical cell types."""
    if value is None:
        return ['null']
    if isinstance(value, int):
        return ['int', str(value)]
    if isinstance(value, float):
        return ['float', value.hex()]
    if isinstance(value, str):
        return ['text', value]
    if isinstance(value, bytes):
        return ['blob', value.hex()]
    return ['sequence', [typed(item) for item in value]]


def digest(value):
    return hashlib.sha256(json.dumps(typed(value), ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def source_state(conn):
    names = sorted(SOURCE_FAMILIES)
    schema = tuple(tuple(r) for r in conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE tbl_name IN (" + ','.join('?' for _ in names) + ') ORDER BY type,name', names))
    rows = {}
    for name in names:
        columns = tuple(r[1] for r in conn.execute(f'PRAGMA table_info("{name}")'))
        rows[name] = (columns, tuple(sorted((tuple(r) for r in conn.execute(f'SELECT * FROM "{name}"')), key=repr)))
    return schema, rows


class SchemaCompatibilityTests(MigrationFixture):
    def historical(self: MigrationFixture, predecessor=PREDECESSOR, additions=(OBLIGATION, READING)):
        """Restore synthetic data by named columns; construct schema with real ALTERs."""
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        fresh_columns = [r[1] for r in self.conn.execute('PRAGMA table_info(utility_services)')]
        original_sql = self.conn.execute("SELECT sql FROM sqlite_master WHERE name='utility_services'").fetchone()[0]
        reference = sqlite3.connect(':memory:')
        try:
            reference.execute(predecessor)
            for declaration in additions:
                reference.execute('ALTER TABLE utility_services ADD COLUMN ' + declaration)
            replacement = reference.execute("SELECT sql FROM sqlite_master WHERE name='utility_services'").fetchone()[0]
        finally:
            reference.close()
        target_columns = {r.split()[0] for r in additions} | {r[1] for r in sqlite_columns(predecessor)}
        statements = []
        for statement in self.conn.iterdump():
            if statement == original_sql + ';':
                statement = replacement + ';'
            if statement.startswith('INSERT INTO "utility_services"'):
                # Missing-column negatives restore only the columns they declare.
                continue
            statements.append(statement)
        connection.executescript('\n'.join(statements))
        columns = [c for c in fresh_columns if c in target_columns]
        connection.executemany('INSERT INTO utility_services (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')', [tuple(row[c] for c in columns) for row in self.conn.execute('SELECT * FROM utility_services')])
        connection.commit()
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    def prepared(self, conn):
        manifest = replace(self.manifest(), source_digest=inventory(conn).source_digest)
        return manifest, preview(conn, manifest)

    def test_public_historical_regression(self):
        upgraded = self.historical()
        manifest, prepared = self.prepared(upgraded)
        self.assertEqual((), prepared.diagnostics)
        self.assertEqual(manifest.source_digest, prepared.source_digest)

    def test_fresh_upgrade_fresh_and_family_population(self):
        first = inventory(self.conn)
        upgraded = self.historical()
        actual = inventory(upgraded)
        last = inventory(self.conn)
        self.assertEqual(first, last)
        missing_extensions = {'household_displaced_accounts', 'household_terminal_settlements', 'household_partial_periods'}
        for extension in sorted(missing_extensions):
            upgraded.execute(f'DROP TABLE {extension}')
        upgraded.commit()
        without_extension = inventory(upgraded)
        self.assertEqual(actual.source_digest, without_extension.source_digest)
        self.assertEqual(tuple(t for t in actual.tables if t.name not in missing_extensions),
                         without_extension.tables)
        db_households.initialize(upgraded)
        self.assertEqual(actual, inventory(upgraded))
        expected_names = SOURCE_FAMILIES + TARGET_FAMILIES + MIGRATION_FAMILIES + UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES + (
            'household_archive_status', *OPTIONAL_TARGET_FAMILIES,
        )
        self.assertEqual(expected_names, tuple(name for name, _ in actual.supported_schema))
        self.assertEqual(len(expected_names), len(set(name for name, _ in actual.supported_schema)))
        differences = [name for (name, before), (_, after) in zip(first.supported_schema, actual.supported_schema, strict=True) if before != after]
        self.assertEqual(['utility_services'], differences)
        table = next(t for t in actual.tables if t.name == 'utility_services')
        self.assertEqual(HISTORICAL_COLUMNS, tuple(c[0] for c in table.schema.columns))
        self.assertEqual(upgraded.execute("SELECT sql FROM sqlite_master WHERE name='utility_services'").fetchone()[0], table.schema.table_definition)
        self.assertIn(", obligation_basis TEXT NOT NULL DEFAULT 'billed' CHECK (obligation_basis IN ('calculated', 'billed')), reading_account_key TEXT NOT NULL DEFAULT '')", table.schema.table_definition)
        self.assertEqual((), preview(self.conn, self.manifest()).diagnostics)

    def assert_rejected(self, connection):
        before = database_content(connection)
        _, prepared = self.prepared(connection)
        self.assertIn(('schema-mismatch', 'utility_services'), {(d.code, d.location) for d in prepared.diagnostics})
        self.assertEqual(before, database_content(connection))
        self.assertEqual(0, connection.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])

    def test_independent_negative_schema_matrix(self):
        checks = (
            "CHECK (billing_mode IN ('calculated', 'billed_only'))",
            "CHECK (catalog_mode IN ('metered', 'fixed', 'billed_only'))",
            "CHECK (active IN (0, 1))",
        )
        cases = []
        for check in checks:
            cases.extend([(check + '-removed', PREDECESSOR.replace(check, ''), (OBLIGATION, READING)),
                          (check + '-widened', PREDECESSOR.replace(check, check.replace('))', ", 'other'))")), (OBLIGATION, READING))])
        obligation_check = "CHECK (obligation_basis IN ('calculated', 'billed'))"
        for changed in (OBLIGATION.replace(obligation_check, ''), OBLIGATION.replace("'billed'))", "'billed', 'other'))")):
            cases.append(('obligation', PREDECESSOR, (changed, READING)))
        cases.extend([
            ('default', PREDECESSOR.replace('DEFAULT 1', 'DEFAULT 0'), (OBLIGATION, READING)),
            ('nullable', PREDECESSOR.replace('title TEXT NOT NULL', 'title TEXT'), (OBLIGATION, READING)),
            ('type', PREDECESSOR.replace('title TEXT', 'title VARCHAR'), (OBLIGATION, READING)),
            ('pk-removed', PREDECESSOR.replace('key TEXT PRIMARY KEY', 'key TEXT'), (OBLIGATION, READING)),
            ('pk-changed', PREDECESSOR.replace('key TEXT PRIMARY KEY', 'key TEXT UNIQUE').replace('title TEXT NOT NULL', 'title TEXT NOT NULL PRIMARY KEY'), (OBLIGATION, READING)),
            ('extra', PREDECESSOR, (OBLIGATION, READING, 'extra TEXT')),
            ('missing-reading', PREDECESSOR, (OBLIGATION,)),
            ('missing-obligation', PREDECESSOR, (READING,)),
            ('order', PREDECESSOR, (READING, OBLIGATION)),
            ('fk', PREDECESSOR.replace('account_key TEXT NOT NULL', 'account_key TEXT REFERENCES accounts(service_name) NOT NULL'), (OBLIGATION, READING)),
        ])
        for label, predecessor, additions in cases:
            with self.subTest(case=label):
                connection = self.historical(predecessor, additions)
                self.assert_rejected(connection)

    def test_index_and_guard_negatives(self):
        for change in ('index', 'missing-guard', 'changed-guard'):
            with self.subTest(change=change):
                connection = self.historical()
                if change == 'index':
                    connection.execute('CREATE INDEX unexpected_service_title ON utility_services(title)')
                else:
                    name, sql = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name='utility_services' ORDER BY name LIMIT 1").fetchone()
                    connection.execute('DROP TRIGGER "' + name + '"')
                    if change == 'changed-guard':
                        connection.execute(sql.replace('BEGIN', 'BEGIN SELECT 1;', 1))
                connection.commit()
                self.assert_rejected(connection)

    def test_inventory_preview_and_apply_preserve_source_and_reopen(self):
        historical = self.historical()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = directory.name + '/upgraded.db'
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        historical.backup(connection)
        connection.execute('PRAGMA foreign_keys=ON')
        # Exercise distinct values in the retained descriptive fields and inactive row.
        connection.execute("UPDATE utility_services SET account_number='legacy-number', reading_caption='caption', empty_description='empty' WHERE key='unused'")
        connection.commit()
        before = source_state(connection)
        population = tuple(r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"))
        dump = tuple(connection.iterdump())
        manifest, prepared = self.prepared(connection)
        self.assertEqual((), prepared.diagnostics)
        self.assertEqual(dump, tuple(connection.iterdump()))
        result = apply(connection, manifest, prepared)
        self.assertTrue(result.completed)
        # Apply intentionally adds archive guards. Retained original schema objects
        # and every source row must still match by their original object identities.
        after_schema, after_rows = source_state(connection)
        for name, (columns, rows) in before[1].items():
            after_columns, retained = after_rows[name]
            self.assertEqual(columns, after_columns)
            self.assertFalse(Counter(rows) - Counter(retained), name)
            if not name.startswith('metering_'):
                self.assertEqual(rows, retained, name)
        self.assertEqual(0, sum(row.unexplained_count for row in result.inventory))
        self.assertTrue(set(before[0]).issubset(set(after_schema)))
        self.assertEqual(set(SOURCE_FAMILIES), set(after_rows))
        self.assertEqual(population, tuple(r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")))
        self.assertEqual('ok', connection.execute('PRAGMA integrity_check').fetchone()[0])
        self.assertEqual([], connection.execute('PRAGMA foreign_key_check').fetchall())
        committed_state = source_state(connection)
        connection.close()
        with sqlite3.connect(path) as reopened:
            self.assertEqual(committed_state, source_state(reopened))
            self.assertEqual('ok', reopened.execute('PRAGMA integrity_check').fetchone()[0])
            self.assertEqual([], reopened.execute('PRAGMA foreign_key_check').fetchall())

    def assert_independent_digests(self, connection):
        actual = inventory(connection)
        payload = []
        for table in sorted(SOURCE_FAMILIES):
            metadata = tuple(connection.execute('PRAGMA table_info("' + table + '")'))
            primary = tuple(r[1] for r in sorted(metadata, key=lambda r: r[5]) if r[5])
            ordering = ','.join('"' + c + '"' for c in primary) if primary else 'rowid'
            rows = tuple(tuple(r) for r in connection.execute('SELECT * FROM "' + table + '" ORDER BY ' + ordering))
            payload.append((table, primary, rows))
            self.assertEqual(digest(rows), next(t.digest for t in actual.tables if t.name == table))
        self.assertEqual(digest(tuple(payload)), actual.source_digest)
        return actual

    def test_independent_digest_and_stale_preview_falsifiers(self):
        for column, value in (('obligation_basis', 'calculated'), ('reading_account_key', 'different'), ('title', 'Changed title'), ('sort_order', 1.25), ('title', b'blob-title')):
            with self.subTest(column=column, value_type=type(value).__name__):
                connection = self.historical()
                before = self.assert_independent_digests(connection)
                manifest, prepared = self.prepared(connection)
                connection.execute('UPDATE utility_services SET "' + column + '"=? WHERE key=\'unused\'', (value,))
                connection.commit()
                after = self.assert_independent_digests(connection)
                self.assertNotEqual(before.source_digest, after.source_digest)
                self.assertNotEqual(next(t.digest for t in before.tables if t.name == 'utility_services'), next(t.digest for t in after.tables if t.name == 'utility_services'))
                self.assertIn('stale-source', {d.code for d in preview(connection, manifest).diagnostics})
                with self.assertRaises(MigrationError):
                    apply(connection, manifest, prepared)
                self.assertEqual(0, connection.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])

    def test_other_family_unique_rejection_control(self):
        connection = self.historical()
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='meter_channels'").fetchone()[0]
        self.assertIn('UNIQUE(service_key, key)', sql)
        dump = '\n'.join(connection.iterdump()).replace(sql, sql.replace('UNIQUE(service_key, key)', 'UNIQUE(service_key, key, title)'), 1)
        with sqlite3.connect(':memory:') as altered:
            altered.executescript(dump)
            before = tuple(altered.iterdump())
            _, prepared = self.prepared(altered)
            self.assertIn(('schema-mismatch', 'meter_channels'), {(d.code, d.location) for d in prepared.diagnostics})
            self.assertEqual(before, tuple(altered.iterdump()))

    def test_ordinary_source_cell_digest_falsifier(self):
        connection = self.historical()
        before = self.assert_independent_digests(connection)
        manifest, prepared = self.prepared(connection)
        connection.execute("UPDATE accounts SET account_number='different' WHERE service_name='gas'")
        connection.commit()
        after = self.assert_independent_digests(connection)
        self.assertNotEqual(before.source_digest, after.source_digest)
        self.assertNotEqual(next(t.digest for t in before.tables if t.name == 'accounts'), next(t.digest for t in after.tables if t.name == 'accounts'))
        self.assertIn('stale-source', {d.code for d in preview(connection, manifest).diagnostics})
        with self.assertRaises(MigrationError):
            apply(connection, manifest, prepared)

    def test_independent_preservation_oracle_detects_corruption(self):
        for corruption in ('cell', 'row', 'schema'):
            with self.subTest(corruption=corruption):
                connection = self.historical()
                before = source_state(connection)
                if corruption == 'cell':
                    connection.execute("UPDATE utility_services SET title='lost' WHERE key='unused'")
                elif corruption == 'row':
                    connection.execute("DELETE FROM meter_readings WHERE channel_id=900")
                else:
                    connection.execute('CREATE INDEX damaged_source_index ON utility_services(title)')
                self.assertNotEqual(before, source_state(connection))


def sqlite_columns(sql):
    connection = sqlite3.connect(':memory:')
    try:
        connection.execute(sql)
        return tuple(connection.execute('PRAGMA table_info(utility_services)'))
    finally:
        connection.close()


class ExtensionIntegrityTests(MigrationFixture):
    def test_invalid_extension_owners_fail_closed_without_writes(self):
        mutations = (
            ("UPDATE utility_meter_metadata SET household_id='foreign'", 'utility_meter_metadata'),
            ("UPDATE utility_meter_capabilities SET unit='wrong'", 'utility_meter_capabilities'),
            ("UPDATE utility_meter_capabilities SET channel_id='absent'", 'utility_meter_capabilities'),
            ("UPDATE utility_compatibility_issues SET owner_id='absent'", 'utility_compatibility_issues'),
            ("UPDATE utility_compatibility_issues SET owner_kind='unknown'", 'utility_compatibility_issues'),
            ("DELETE FROM utility_meter_metadata", 'utility_meter_capabilities'),
            ("INSERT INTO utility_agreements VALUES ('absent','foreign',NULL,'legacy',0)", 'utility_agreements'),
            ("INSERT INTO utility_measurement_bindings VALUES ('foreign','absent','x','2026-01','main','single','legacy')", 'utility_measurement_bindings'),
            ("INSERT INTO utility_source_terms VALUES ('absent','x','2026-01','real-gas','main')", 'utility_source_terms'),
        )
        self.conn.execute('PRAGMA foreign_keys=OFF')
        for sql, table in mutations:
            with self.subTest(table=table, sql=sql):
                self.conn.execute('SAVEPOINT invalid_owner')
                self.conn.execute(sql)
                before = tuple(self.conn.iterdump())
                with self.assertRaisesRegex(MigrationError, table):
                    preview(self.conn, self.manifest())
                self.assertEqual(before, tuple(self.conn.iterdump()))
                self.conn.execute('ROLLBACK TO invalid_owner')
                self.conn.execute('RELEASE invalid_owner')

    def test_extension_population_and_schema_are_mandatory(self):
        for table in UTILITY_CONFIGURATION_FAMILIES:
            with self.subTest(table=table):
                self.conn.execute('PRAGMA foreign_keys=OFF')
                self.conn.execute('SAVEPOINT missing_table')
                self.conn.execute('DROP TABLE ' + table)
                with self.assertRaisesRegex(MigrationError, 'Unsupported table population'):
                    inventory(self.conn)
                self.conn.execute('ROLLBACK TO missing_table')
                self.conn.execute('RELEASE missing_table')
        self.conn.execute('ALTER TABLE utility_meter_metadata ADD COLUMN unexpected TEXT')
        prepared = preview(self.conn, self.manifest())
        self.assertIn(('schema-mismatch', 'utility_meter_metadata'), {(d.code, d.location) for d in prepared.diagnostics})
