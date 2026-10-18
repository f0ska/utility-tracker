"""Opt-in monthly meter schema and persistent accidental-writer guards."""
import sqlite3


class MeteringStorageError(ValueError):
    """Invalid storage input or inconsistent persisted metering state."""


# Individual statements keep SQLite DDL inside the initializer's transaction.
_TABLES = {
    'schema_versions': 'version INTEGER PRIMARY KEY',
    'households': '''household_id TEXT PRIMARY KEY NOT NULL CHECK(trim(household_id) <> ''),
        name TEXT NOT NULL CHECK(trim(name) <> ''), address TEXT''',
    'suppliers': '''supplier_id TEXT PRIMARY KEY NOT NULL CHECK(trim(supplier_id) <> ''),
        name TEXT NOT NULL CHECK(trim(name) <> '')''',
    'supplier_accounts': '''supplier_account_id TEXT PRIMARY KEY NOT NULL CHECK(trim(supplier_account_id) <> ''),
        household_id TEXT NOT NULL REFERENCES metering_households(household_id),
        supplier_id TEXT NOT NULL REFERENCES metering_suppliers(supplier_id), account_number TEXT NOT NULL''',
    'streams': '''stream_id TEXT PRIMARY KEY NOT NULL CHECK(trim(stream_id) <> ''),
        household_id TEXT NOT NULL REFERENCES metering_households(household_id),
        revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0)''',
    'channels': '''stream_id TEXT NOT NULL REFERENCES metering_streams(stream_id),
        channel_id TEXT NOT NULL CHECK(trim(channel_id) <> ''), role TEXT NOT NULL CHECK(trim(role) <> ''),
        unit TEXT NOT NULL CHECK(trim(unit) <> ''), sort_order INTEGER NOT NULL CHECK(sort_order >= 0),
        PRIMARY KEY(stream_id, channel_id), UNIQUE(stream_id, sort_order)''',
    'service_bindings': '''household_id TEXT NOT NULL REFERENCES metering_households(household_id),
        service_key TEXT NOT NULL REFERENCES utility_services(key),
        payment_supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id),
        submission_supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id),
        PRIMARY KEY(household_id, service_key)''',
    'component_bindings': '''household_id TEXT NOT NULL, service_key TEXT NOT NULL,
        component_id INTEGER NOT NULL REFERENCES tariff_components(id), stream_id TEXT NOT NULL, channel_id TEXT NOT NULL,
        PRIMARY KEY(household_id, component_id),
        FOREIGN KEY(household_id, service_key) REFERENCES metering_service_bindings(household_id, service_key),
        FOREIGN KEY(stream_id, channel_id) REFERENCES metering_channels(stream_id, channel_id)''',
    'episodes': '''episode_id TEXT PRIMARY KEY NOT NULL CHECK(trim(episode_id) <> ''),
        stream_id TEXT NOT NULL REFERENCES metering_streams(stream_id), opening_month TEXT NOT NULL,
        opening_sequence INTEGER NOT NULL CHECK(opening_sequence >= 0), closing_month TEXT,
        closing_sequence INTEGER CHECK(closing_sequence >= 0),
        CHECK((closing_month IS NULL) = (closing_sequence IS NULL)),
        UNIQUE(stream_id, opening_month, opening_sequence), UNIQUE(episode_id, stream_id)''',
    'episode_values': '''episode_id TEXT NOT NULL, stream_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('opening', 'closing', 'monthly')), month TEXT NOT NULL,
        channel_id TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(episode_id, kind, month, channel_id),
        FOREIGN KEY(episode_id, stream_id) REFERENCES metering_episodes(episode_id, stream_id),
        FOREIGN KEY(stream_id, channel_id) REFERENCES metering_channels(stream_id, channel_id)''',
    'reading_months': '''episode_id TEXT NOT NULL REFERENCES metering_episodes(episode_id),
        month TEXT NOT NULL, PRIMARY KEY(episode_id, month)''',
}


def initialize(connection: sqlite3.Connection) -> None:
    """Initialize v2 or upgrade v1, without activating any legacy service."""
    if connection.in_transaction:
        raise MeteringStorageError('Initialization requires no pending transaction')
    try:
        connection.execute('BEGIN IMMEDIATE')
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {'utility_services', 'tariff_components', 'meter_channels'} <= tables:
            raise MeteringStorageError('Initialize the normalized database first')
        required = {'metering_' + name for name in _TABLES}
        present = tables & required
        if present:
            if present != required:
                raise MeteringStorageError('Incomplete metering schema')
            versions = [row[0] for row in connection.execute('SELECT version FROM metering_schema_versions')]
            if versions == [2] and not {'metering_' + name for name in _V2_TABLES} <= tables:
                raise MeteringStorageError('Incomplete version two metering schema')
            if versions not in ([1], [2]):
                raise MeteringStorageError('Unsupported or incomplete metering schema version')
            index = connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'metering_one_open_episode'").fetchone()
            if index is None:
                raise MeteringStorageError('Incomplete metering schema index')
        else:
            for name, definition in _TABLES.items():
                connection.execute(f'CREATE TABLE metering_{name} ({definition})')
            connection.execute('CREATE UNIQUE INDEX metering_one_open_episode ON metering_episodes(stream_id) WHERE closing_month IS NULL')
            connection.execute('INSERT INTO metering_schema_versions VALUES (1)')
        _upgrade_v2(connection)
        if connection.execute('SELECT 1 FROM metering_write_scope').fetchone():
            raise MeteringStorageError('Persisted metering write scope is invalid')
        connection.commit()
    except Exception:
        connection.rollback()
        raise


_V2_TABLES = {
    'activations': """stream_id TEXT PRIMARY KEY REFERENCES metering_streams,
        household_id TEXT NOT NULL REFERENCES metering_households,
        first_month TEXT NOT NULL, baseline_source TEXT NOT NULL
        CHECK(baseline_source IN ('manual', 'confirmed_legacy', 'mixed_confirmed_legacy', 'absent'))""",
    'legacy_channels': """legacy_channel_id INTEGER PRIMARY KEY REFERENCES meter_channels,
        service_key TEXT NOT NULL REFERENCES utility_services(key),
        stream_id TEXT NOT NULL REFERENCES metering_activations, channel_id TEXT NOT NULL,
        UNIQUE(stream_id, channel_id)""",
    'active_services': """service_key TEXT PRIMARY KEY REFERENCES utility_services(key),
        household_id TEXT NOT NULL REFERENCES metering_households,
        stream_id TEXT NOT NULL REFERENCES metering_activations""",
    'charge_provenance': """period TEXT NOT NULL, service_key TEXT NOT NULL,
        source_kind TEXT NOT NULL CHECK(source_kind IN ('legacy', 'episodes')),
        payload_version INTEGER NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(period, service_key),
        FOREIGN KEY(period, service_key) REFERENCES charges(period, service_key)""",
    'write_scope': """service_key TEXT NOT NULL, period TEXT NOT NULL,
        purpose TEXT NOT NULL CHECK(purpose IN ('episode_save', 'provenance_correction')),
        PRIMARY KEY(service_key, period)""",
}


def enabled(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metering_activations'").fetchone() is not None


def _upgrade_v2(connection: sqlite3.Connection) -> None:
    for name, definition in _V2_TABLES.items():
        connection.execute(f'CREATE TABLE IF NOT EXISTS metering_{name} ({definition})')
    for table in ('meter_readings', 'charge_quantities', 'charges', 'charge_lines'):
        for operation, refs in (('INSERT', ('NEW',)), ('DELETE', ('OLD',)), ('UPDATE', ('OLD', 'NEW'))):
            predicates = []
            for ref in refs:
                if table == 'meter_readings':
                    source = f"JOIN metering_legacy_channels m ON m.stream_id=a.stream_id WHERE m.legacy_channel_id={ref}.channel_id"
                    scope = ''  # Activated endpoints never belong in the legacy table.
                else:
                    source = f"JOIN metering_active_services m ON m.stream_id=a.stream_id WHERE m.service_key={ref}.service_key" if table != 'charge_quantities' else f"JOIN metering_active_services m ON m.stream_id=a.stream_id JOIN tariff_components t ON t.service_key=m.service_key WHERE t.id={ref}.component_id"
                    scope = f" AND NOT EXISTS(SELECT 1 FROM metering_write_scope w WHERE w.service_key=m.service_key AND w.period={ref}.period)"
                predicates.append(f"EXISTS(SELECT 1 FROM metering_activations a {source} AND {ref}.period >= a.first_month{scope})")
            predicate = ' OR '.join(predicates)
            if table == 'charges' and operation == 'UPDATE':
                predicate = f"({predicate}) AND (OLD.period IS NOT NEW.period OR OLD.service_key IS NOT NEW.service_key OR OLD.calculated IS NOT NEW.calculated)"
            connection.execute(f"CREATE TRIGGER IF NOT EXISTS metering_guard_{table}_{operation.lower()} BEFORE {operation} ON {table} WHEN {predicate} BEGIN SELECT RAISE(ABORT, 'Activated metering requires episode authority'); END")
    connection.execute('DELETE FROM metering_schema_versions')
    connection.execute('INSERT INTO metering_schema_versions VALUES (2)')
