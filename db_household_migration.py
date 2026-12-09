"""Additive migration archive and completed-source write protection."""
import json
import sqlite3

from core.household_migration import SOURCE_FAMILIES
from core.households import HouseholdError

FROZEN_SOURCE_TABLES = tuple(table for table in SOURCE_FAMILIES if not table.startswith(('metering_', 'household_'))) + (
    'metering_service_bindings', 'metering_component_bindings', 'metering_activations',
    'metering_legacy_channels', 'metering_active_services', 'metering_charge_provenance',
)

TABLES = {
    'runs': '''migration_id TEXT PRIMARY KEY NOT NULL, source_digest TEXT NOT NULL,
        mapping_digest TEXT NOT NULL, cutover_month TEXT NOT NULL, manifest_version INTEGER NOT NULL CHECK(manifest_version IN (1,2,3)),
        reconciliation TEXT NOT NULL, completed INTEGER NOT NULL CHECK(completed IN (0,1))''',
    'source_rows': '''migration_id TEXT NOT NULL REFERENCES household_migration_runs(migration_id),
        source_table TEXT NOT NULL, source_pk TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(migration_id,source_table,source_pk)''',
    'keys': '''migration_id TEXT NOT NULL REFERENCES household_migration_runs(migration_id),
        source_table TEXT NOT NULL, source_pk TEXT NOT NULL, target_table TEXT NOT NULL, target_id TEXT NOT NULL,
        PRIMARY KEY(migration_id,source_table,source_pk,target_table,target_id),
        CHECK(target_table<>'household_plan_components' OR source_table='tariff_components'),
        CHECK(target_table<>'household_plan_rates' OR source_table='tariff_rates')''',
    'households': '''migration_id TEXT NOT NULL REFERENCES household_migration_runs(migration_id),
        household_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_households(household_id), cutover_month TEXT NOT NULL''',
    'streams': '''migration_id TEXT NOT NULL REFERENCES household_migration_runs(migration_id),
        stream_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_streams(stream_id), household_id TEXT NOT NULL REFERENCES metering_households(household_id), cutover_month TEXT NOT NULL''',
    'charge_facts': '''migration_id TEXT NOT NULL REFERENCES household_migration_runs(migration_id),
        household_id TEXT NOT NULL, month TEXT NOT NULL, service_id TEXT NOT NULL,
        calculated_eligible INTEGER NOT NULL CHECK(calculated_eligible IN (0,1)),
        PRIMARY KEY(household_id,month,service_id),
        FOREIGN KEY(household_id,month,service_id) REFERENCES household_charges(household_id,month,service_id)''',
}

KEYS_INDEX_SQL = "CREATE UNIQUE INDEX household_migration_keys_target_unique ON household_migration_keys(target_table,target_id) WHERE target_table NOT IN ('household_plan_components','household_plan_rates')"


def initialize(connection: sqlite3.Connection) -> None:
    """Use the caller's transaction; never commit or transfer facts."""
    if not connection.in_transaction:
        raise HouseholdError('Migration schema requires caller transaction')
    present = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'household_migration_%'")}
    expected = {'household_migration_' + name for name in TABLES}
    if present and present != expected:
        raise HouseholdError('Incomplete migration schema')
    if present:
        with sqlite3.connect(':memory:') as reference:
            for name, definition in TABLES.items():
                table = 'household_migration_' + name
                reference.execute(f'CREATE TABLE {table} ({definition})')
                if name == 'keys':
                    reference.execute(KEYS_INDEX_SQL)
                for pragma in ('table_info', 'foreign_key_list', 'index_list'):
                    actual = [tuple(r) for r in connection.execute(f'PRAGMA {pragma}({table})')]
                    wanted = [tuple(r) for r in reference.execute(f'PRAGMA {pragma}({table})')]
                    if actual != wanted:
                        raise HouseholdError('Unsupported migration schema: ' + table)
                if name == 'keys':
                    table_sql = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                    reference_sql = reference.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                    index_name = 'household_migration_keys_target_unique'
                    index = connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index_name,)).fetchone()
                    actual_info = [tuple(r) for r in connection.execute(f'PRAGMA index_xinfo({index_name})')]
                    wanted_info = [tuple(r) for r in reference.execute(f'PRAGMA index_xinfo({index_name})')]
                    if table_sql is None or reference_sql is None or table_sql[0] != reference_sql[0] or index is None or index[0] != KEYS_INDEX_SQL or actual_info != wanted_info:
                        raise HouseholdError('Unsupported migration schema index or constraints: ' + table)
                guards = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,))}
                required = {table + '_update', table + '_delete'}
                if name != 'runs':
                    required.add(table + '_insert')
                if not required <= guards:
                    raise HouseholdError('Missing migration archive guards: ' + table)
        existing = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        guards = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        required = {f'household_migration_freeze_{table}_{operation}' for table in FROZEN_SOURCE_TABLES if table in existing for operation in ('insert', 'update', 'delete')}
        if not required <= guards:
            raise HouseholdError('Missing migrated source guards')
        return
    for name, definition in TABLES.items():
        table = 'household_migration_' + name
        connection.execute(f'CREATE TABLE {table} ({definition})')
        if name == 'keys':
            connection.execute(KEYS_INDEX_SQL)
        for operation in ('UPDATE', 'DELETE'):
            predicate = '1' if name != 'runs' else ('OLD.completed=1' if operation == 'UPDATE' else '1')
            connection.execute(f"CREATE TRIGGER {table}_{operation.lower()} BEFORE {operation} ON {table} WHEN {predicate} BEGIN SELECT RAISE(ABORT,'Migration archive is immutable'); END")
        if name != 'runs':
            connection.execute(f"CREATE TRIGGER {table}_insert BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM household_migration_runs WHERE migration_id=NEW.migration_id AND completed=1) BEGIN SELECT RAISE(ABORT,'Migration archive is complete'); END")
    # Shared physical metering facts continue through household ownership checks.
    existing_tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in FROZEN_SOURCE_TABLES:
        if table not in existing_tables:
            continue
        for operation in ('INSERT', 'UPDATE', 'DELETE'):
            connection.execute(f"CREATE TRIGGER household_migration_freeze_{table}_{operation.lower()} BEFORE {operation} ON {table} WHEN EXISTS(SELECT 1 FROM household_migration_runs WHERE completed=1) BEGIN SELECT RAISE(ABORT,'Legacy source migrated; use household workspace'); END")


def household_cutover_month(connection: sqlite3.Connection, household_id: str) -> str | None:
    row = connection.execute('SELECT h.cutover_month FROM household_migration_households h JOIN household_migration_runs r USING(migration_id) WHERE h.household_id=? AND r.completed=1', (household_id,)).fetchone()
    return row[0] if row else None


def assert_cutover(connection: sqlite3.Connection, household_id: str, month: str) -> None:
    cutoff = household_cutover_month(connection, household_id)
    if cutoff is not None and month < cutoff:
        raise HouseholdError('Month precedes migration cutover')


def is_imported_placeholder(connection: sqlite3.Connection, household_id: str, month: str) -> bool:
    """Recognize only completed, owned, post-cutover unsaved period imports."""
    target_id = json.dumps((household_id, month), ensure_ascii=False, separators=(',', ':'))
    return connection.execute('''SELECT 1 FROM household_periods p
        JOIN household_migration_keys k ON k.target_table='household_periods'
            AND k.source_table='periods' AND k.target_id=?
        JOIN household_migration_runs r ON r.migration_id=k.migration_id AND r.completed=1
        JOIN household_migration_households h ON h.migration_id=r.migration_id
            AND h.household_id=p.household_id
        WHERE p.household_id=? AND p.month=? AND p.revision=0
            AND p.month>=h.cutover_month
            AND NOT EXISTS(SELECT 1 FROM household_charges c
                WHERE c.household_id=p.household_id AND c.month=p.month)''',
        (target_id, household_id, month)).fetchone() is not None
