"""Additive, empty household workspace schema; never adopts legacy facts."""
import sqlite3
from collections.abc import Container

from core.household_migration.families import (
    CLOSED_ACCOUNT_MONTH_TABLE,
    DISPLACED_ACCOUNT_TABLE,
    HOUSEHOLD_ARCHIVE_TABLE,
    METER_INSTALLATION_FAMILIES,
    PARTIAL_PERIOD_TABLE,
    PROVIDER_HANDOFF_TABLE,
    REPORTING_CALENDAR_FAMILIES,
    RESOURCE_STOP_TABLE,
    TERMINAL_SETTLEMENT_TABLE,
)
from core.households import HouseholdError


def _month(column: str) -> str:
    return f"{column} TEXT NOT NULL CHECK(length({column})=7 AND {column} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]' AND substr({column},1,4) BETWEEN '0001' AND '9999' AND substr({column},6,2) BETWEEN '01' AND '12')"


_OWNER = 'household_id TEXT NOT NULL REFERENCES metering_households(household_id)'
_REVISION = 'revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0)'
_SERVICE = 'FOREIGN KEY(household_id,service_id) REFERENCES household_services(household_id,service_id)'
_ACCOUNT = 'FOREIGN KEY(household_id,account_id) REFERENCES household_accounts(household_id,account_id)'
_CHARGE = 'FOREIGN KEY(household_id,month,service_id) REFERENCES household_charges(household_id,month,service_id)'
_REPORTING_SCHEMAS = dict(zip(REPORTING_CALENDAR_FAMILIES, (
    f'''CREATE TABLE household_reporting_default (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        days INTEGER NOT NULL CHECK(typeof(days)='integer'), {_REVISION})''',
    f'''CREATE TABLE household_reporting_overrides (
        provider_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_suppliers(supplier_id) ON DELETE CASCADE,
        days INTEGER CHECK(typeof(days) IN ('null','integer')), {_REVISION})''',
    f'''CREATE TABLE household_reporting_openings (
        household_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_households(household_id) ON DELETE CASCADE,
        {_month('month')})''',
), strict=True))


def initialize_reporting_calendar(connection: sqlite3.Connection, tables: Container[str]) -> None:
    for table, schema in _REPORTING_SCHEMAS.items():
        if table not in tables:
            connection.execute(schema)
            continue
        actual = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name=? AND type='table'", (table,),
        ).fetchone()[0]
        if actual != schema or connection.execute(f'PRAGMA foreign_key_check({table})').fetchone():
            raise HouseholdError('Incompatible reporting calendar schema or data: ' + table)
    connection.execute('INSERT OR IGNORE INTO household_reporting_default VALUES (1,0,0)')


_TERMINAL_SCHEMAS = {
    CLOSED_ACCOUNT_MONTH_TABLE: f'''CREATE TABLE {CLOSED_ACCOUNT_MONTH_TABLE} (
        household_id TEXT NOT NULL, account_id TEXT NOT NULL, {_month('month')},
        PRIMARY KEY(household_id,account_id,month), {_ACCOUNT})''',
    PROVIDER_HANDOFF_TABLE: f'''CREATE TABLE {PROVIDER_HANDOFF_TABLE} (
        household_id TEXT NOT NULL, retiring_service_id TEXT NOT NULL, successor_service_id TEXT NOT NULL,
        {_month('month')}, switch_date TEXT NOT NULL CHECK(length(switch_date)=10
            AND substr(switch_date,1,7)=month AND substr(switch_date,9,2)>'01'
            AND date(switch_date,'+0 days') IS NOT NULL AND date(switch_date,'+0 days')=switch_date),
        PRIMARY KEY(household_id,retiring_service_id), UNIQUE(household_id,successor_service_id),
        CHECK(retiring_service_id<>successor_service_id),
        FOREIGN KEY(household_id,retiring_service_id) REFERENCES household_services(household_id,service_id),
        FOREIGN KEY(household_id,successor_service_id) REFERENCES household_services(household_id,service_id))''',
    RESOURCE_STOP_TABLE: f'''CREATE TABLE {RESOURCE_STOP_TABLE} (
        household_id TEXT NOT NULL, service_id TEXT NOT NULL, {_month('month')},
        closure_date TEXT NOT NULL CHECK(length(closure_date)=10 AND substr(closure_date,1,7)=month
            AND date(closure_date,'+0 days') IS NOT NULL AND date(closure_date,'+0 days')=closure_date),
        scope TEXT NOT NULL CHECK(json_valid(scope)),
        PRIMARY KEY(household_id,service_id,month), {_SERVICE})''',
    TERMINAL_SETTLEMENT_TABLE: f'''CREATE TABLE {TERMINAL_SETTLEMENT_TABLE} (
        household_id TEXT NOT NULL, {_month('month')}, service_id TEXT NOT NULL,
        closure_date TEXT NOT NULL CHECK(length(closure_date)=10 AND substr(closure_date,1,7)=month
            AND date(closure_date,'+0 days') IS NOT NULL AND date(closure_date,'+0 days')=closure_date),
        payload TEXT NOT NULL CHECK(json_valid(payload)),
        PRIMARY KEY(household_id,month,service_id), {_CHARGE})''',
    PARTIAL_PERIOD_TABLE: f'''CREATE TABLE {PARTIAL_PERIOD_TABLE} (
        household_id TEXT NOT NULL, {_month('month')}, PRIMARY KEY(household_id,month),
        FOREIGN KEY(household_id,month) REFERENCES household_periods(household_id,month))''',
}
_TABLES = {
    'write_scope': f'''household_id TEXT NOT NULL REFERENCES metering_households(household_id), {_month('month')}, service_id TEXT NOT NULL,
        purpose TEXT NOT NULL CHECK(purpose IN ('period_save','correction')),
        PRIMARY KEY(household_id,month,service_id), {_SERVICE}''',
    'schema_versions': 'version INTEGER PRIMARY KEY CHECK(version=2)',
    'services': f'''service_id TEXT PRIMARY KEY NOT NULL CHECK(trim(service_id)<>''), {_OWNER},
        preset_key TEXT, preset_version INTEGER CHECK(preset_version>0),
        catalog_service_id TEXT REFERENCES utility_catalog_services(catalog_service_id),
        title TEXT NOT NULL CHECK(trim(title)<>''), sort_order INTEGER NOT NULL DEFAULT 0, {_REVISION},
        UNIQUE(household_id,service_id)''',
    'accounts': f'''account_id TEXT PRIMARY KEY NOT NULL CHECK(trim(account_id)<>''), {_OWNER},
        supplier_account_id TEXT UNIQUE REFERENCES metering_supplier_accounts(supplier_account_id),
        title TEXT NOT NULL, {_REVISION}, UNIQUE(household_id,account_id)''',
    'plans': f'''plan_id TEXT PRIMARY KEY NOT NULL CHECK(trim(plan_id)<>''),
        supplier_id TEXT REFERENCES metering_suppliers(supplier_id), name TEXT NOT NULL,
        structure_signature TEXT NOT NULL, {_REVISION}''',
    'plan_components': '''plan_id TEXT NOT NULL REFERENCES household_plans(plan_id),
        component_key TEXT NOT NULL, title TEXT NOT NULL, charge_kind TEXT NOT NULL
        CHECK(charge_kind IN ('metered','fixed','quantity')), unit TEXT NOT NULL DEFAULT '',
        channel_role TEXT, measurement_unit TEXT,
        CHECK((charge_kind='metered')=(channel_role IS NOT NULL)),
        PRIMARY KEY(plan_id,component_key)''',
    'plan_rates': '''plan_id TEXT NOT NULL, component_key TEXT NOT NULL,
        effective_from TEXT NOT NULL CHECK(length(effective_from)=10 AND date(effective_from,'+0 days') IS NOT NULL AND date(effective_from,'+0 days')=effective_from),
        value TEXT, PRIMARY KEY(plan_id,component_key,effective_from),
        FOREIGN KEY(plan_id,component_key) REFERENCES household_plan_components(plan_id,component_key)''',
    'assignments': f'''{_OWNER}, service_id TEXT NOT NULL, {_month('effective_month')},
        account_id TEXT NOT NULL, submission_supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id),
        plan_id TEXT REFERENCES household_plans(plan_id), provider_id TEXT REFERENCES metering_suppliers(supplier_id),
        billing_method TEXT CHECK(billing_method IN ('metered','fixed','monthly_amount','legacy_quantity')), {_REVISION},
        PRIMARY KEY(household_id,service_id,effective_month), {_SERVICE}, {_ACCOUNT}''',
    'activity': f'''{_OWNER}, service_id TEXT NOT NULL, {_month('effective_month')},
        active INTEGER NOT NULL CHECK(active IN (0,1)), {_REVISION},
        PRIMARY KEY(household_id,service_id,effective_month), {_SERVICE}''',
    'component_bindings': f'''{_OWNER}, service_id TEXT NOT NULL, component_key TEXT NOT NULL,
        stream_id TEXT NOT NULL, channel_id TEXT NOT NULL,
        PRIMARY KEY(household_id,service_id,component_key), {_SERVICE},
        FOREIGN KEY(stream_id,channel_id) REFERENCES metering_channels(stream_id,channel_id)''',
    'quantity_defaults': f'''{_OWNER}, service_id TEXT NOT NULL, component_key TEXT NOT NULL,
        value TEXT NOT NULL, PRIMARY KEY(household_id,service_id,component_key), {_SERVICE}''',
    'periods': f'''{_OWNER}, {_month('month')}, {_REVISION}, PRIMARY KEY(household_id,month)''',
    'charges': f'''{_OWNER}, {_month('month')}, service_id TEXT NOT NULL,
        account_id TEXT NOT NULL, plan_id TEXT REFERENCES household_plans(plan_id),
        provider_id TEXT REFERENCES metering_suppliers(supplier_id),
        billing_method TEXT NOT NULL DEFAULT 'legacy_quantity' CHECK(billing_method IN ('metered','fixed','monthly_amount','legacy_quantity')),
        catalog_service_id TEXT REFERENCES utility_catalog_services(catalog_service_id),
        {_month('assignment_month')}, preset_key TEXT, preset_version INTEGER,
        title TEXT NOT NULL, payment_account_text TEXT, submission_account_text TEXT,
        payment_supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id),
        submission_supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id),
        calculated TEXT, billed TEXT, obligation_basis TEXT NOT NULL CHECK(obligation_basis IN ('calculated','billed')),
        {_REVISION}, PRIMARY KEY(household_id,month,service_id), {_SERVICE}, {_ACCOUNT},
        FOREIGN KEY(household_id,month) REFERENCES household_periods(household_id,month),
        FOREIGN KEY(household_id,service_id,assignment_month) REFERENCES household_assignments(household_id,service_id,effective_month)''',
    'charge_lines': f'''household_id TEXT NOT NULL, month TEXT NOT NULL, service_id TEXT NOT NULL,
        line_index INTEGER NOT NULL CHECK(line_index>=0), component_key TEXT NOT NULL, title TEXT NOT NULL,
        charge_kind TEXT NOT NULL CHECK(charge_kind IN ('metered','fixed','quantity')), unit TEXT NOT NULL DEFAULT '',
        quantity TEXT, rate TEXT NOT NULL, amount TEXT NOT NULL, interval_start TEXT, interval_end TEXT,
        PRIMARY KEY(household_id,month,service_id,line_index), {_CHARGE}''',
    'charge_inputs': f'''household_id TEXT NOT NULL, month TEXT NOT NULL, service_id TEXT NOT NULL,
        component_key TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(household_id,month,service_id,component_key), {_CHARGE}''',
    'charge_provenance': f'''household_id TEXT NOT NULL, month TEXT NOT NULL, service_id TEXT NOT NULL,
        payload_version INTEGER NOT NULL CHECK(payload_version>0), payload TEXT NOT NULL,
        PRIMARY KEY(household_id,month,service_id), {_CHARGE}''',
    'payments': f'''fact_id TEXT PRIMARY KEY NOT NULL, {_OWNER}, account_id TEXT NOT NULL,
        {_month('effective_month')}, amount TEXT NOT NULL, paid_date TEXT,
        source_month TEXT, source_service_id TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK((source_month IS NULL)=(source_service_id IS NULL)),
        UNIQUE(household_id,account_id,fact_id), {_ACCOUNT},
        FOREIGN KEY(household_id,source_month,source_service_id) REFERENCES household_charges(household_id,month,service_id)''',
    'adjustments': f'''fact_id TEXT PRIMARY KEY NOT NULL, {_OWNER}, account_id TEXT NOT NULL,
        {_month('effective_month')}, amount TEXT NOT NULL, reason TEXT NOT NULL CHECK(trim(reason)<>''),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(household_id,account_id,fact_id), {_ACCOUNT}''',
    'skips': f'''fact_id TEXT PRIMARY KEY NOT NULL, household_id TEXT NOT NULL, month TEXT NOT NULL,
        service_id TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(household_id,fact_id), {_CHARGE}''',
    'workspace_state': '''singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        workspace_kind TEXT NOT NULL CHECK(workspace_kind IN ('legacy','household')),
        household_id TEXT REFERENCES metering_households(household_id),
        CHECK((workspace_kind='household')=(household_id IS NOT NULL))''',
    'stream_collection': f'''stream_id TEXT PRIMARY KEY REFERENCES metering_streams(stream_id), {_OWNER},
        {_month('last_active_month')}, dormant_after_month TEXT, {_REVISION},
        CHECK(dormant_after_month IS NULL OR (length(dormant_after_month)=7 AND dormant_after_month=last_active_month))''',
}
for _kind, _original in (('payment', 'payments'), ('adjustment', 'adjustments')):
    _TABLES[f'{_kind}_reversals'] = f'''fact_id TEXT PRIMARY KEY NOT NULL, household_id TEXT NOT NULL,
        account_id TEXT NOT NULL, reason TEXT NOT NULL CHECK(trim(reason)<>''),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(household_id,account_id,fact_id) REFERENCES household_{_original}(household_id,account_id,fact_id)'''
_TABLES['skip_reversals'] = '''fact_id TEXT PRIMARY KEY NOT NULL, household_id TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(trim(reason)<>''), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(household_id,fact_id) REFERENCES household_skips(household_id,fact_id)'''


def _trigger(connection: sqlite3.Connection, name: str, table: str, operation: str, predicate: str, message: str) -> None:
    connection.execute(f"CREATE TRIGGER {name} BEFORE {operation} ON household_{table} WHEN {predicate} BEGIN SELECT RAISE(ABORT, '{message}'); END")


HOUSEHOLD_ARCHIVE_SCHEMA = (
    f'CREATE TABLE {HOUSEHOLD_ARCHIVE_TABLE} (household_id TEXT PRIMARY KEY NOT NULL '
    'REFERENCES metering_households(household_id))'
)


DISPLACED_ACCOUNT_SCHEMA = (
    f'CREATE TABLE {DISPLACED_ACCOUNT_TABLE} (household_id TEXT NOT NULL, service_id TEXT NOT NULL, '
    f'account_id TEXT NOT NULL, PRIMARY KEY(household_id,service_id,account_id), {_SERVICE}, {_ACCOUNT})'
)


METER_INSTALLATION_SCHEMA = (
    f'CREATE TABLE {METER_INSTALLATION_FAMILIES[0]} ('
    'episode_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_episodes(episode_id), '
    'installation_id TEXT NOT NULL REFERENCES household_meter_installations(episode_id), '
    f'{_OWNER}, name TEXT NOT NULL, serial_number TEXT NOT NULL, zone_names TEXT NOT NULL, '
    f'installed_on TEXT, removed_on TEXT, removed_month TEXT, physical_final TEXT, final_consumers TEXT, resource_type TEXT, {_REVISION})'
)


_MANUAL_METER_BINDING_SCHEMA_WITHOUT_DISPLACED = (
    f'CREATE TABLE {METER_INSTALLATION_FAMILIES[1]} ({_OWNER}, service_id TEXT NOT NULL, '
    f'{_month("effective_month")}, component_key TEXT NOT NULL, sources TEXT NOT NULL, '
    f'PRIMARY KEY(household_id,service_id,effective_month,component_key), {_SERVICE})'
)


_DISPLACED_SOURCES_COLUMN = "displaced_sources TEXT NOT NULL DEFAULT '{}'"
MANUAL_METER_BINDING_SCHEMA = _MANUAL_METER_BINDING_SCHEMA_WITHOUT_DISPLACED.replace(
    'PRIMARY KEY', f'{_DISPLACED_SOURCES_COLUMN}, PRIMARY KEY', 1,
)


def initialize(connection: sqlite3.Connection) -> None:
    """Create version two atomically, or validate an already initialized schema."""
    if connection.in_transaction:
        raise HouseholdError('Initialization requires no pending transaction')
    connection.execute('PRAGMA foreign_keys=ON')
    try:
        connection.execute('BEGIN IMMEDIATE')
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {'household_' + name for name in _TABLES}
        if not {'utility_services', 'charges', 'metering_households', 'metering_channels', 'metering_schema_versions'} <= tables:
            raise HouseholdError('Initialize normalized and metering schemas first')
        present = tables & required
        if present:
            if present != required:
                raise HouseholdError('Unsupported or incomplete household schema; regeneration required')
            if [row[0] for row in connection.execute('SELECT version FROM household_schema_versions')] != [2]:
                raise HouseholdError('Unsupported household schema; regeneration required')
            for name, definition in _TABLES.items():
                actual = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", ('household_' + name,)).fetchone()[0]
                if actual != f'CREATE TABLE household_{name} ({definition})':
                    raise HouseholdError('Incompatible household schema; regeneration required: ' + name)
        else:
            for name, definition in _TABLES.items():
                connection.execute(f'CREATE TABLE household_{name} ({definition})')
            _guards(connection)
            connection.execute('INSERT INTO household_schema_versions VALUES (2)')
        if HOUSEHOLD_ARCHIVE_TABLE not in tables:
            connection.execute(HOUSEHOLD_ARCHIVE_SCHEMA)
        else:
            schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (HOUSEHOLD_ARCHIVE_TABLE,),
            ).fetchone()[0]
            if schema != HOUSEHOLD_ARCHIVE_SCHEMA:
                raise HouseholdError('Incompatible household archive schema')
        if DISPLACED_ACCOUNT_TABLE not in tables:
            connection.execute(DISPLACED_ACCOUNT_SCHEMA)
        else:
            schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (DISPLACED_ACCOUNT_TABLE,),
            ).fetchone()[0]
            if schema != DISPLACED_ACCOUNT_SCHEMA or connection.execute(
                f'PRAGMA foreign_key_check({DISPLACED_ACCOUNT_TABLE})'
            ).fetchone():
                raise HouseholdError('Incompatible displaced payment account data')
        for table, schema in zip(METER_INSTALLATION_FAMILIES, (METER_INSTALLATION_SCHEMA, MANUAL_METER_BINDING_SCHEMA), strict=True):
            if table not in tables:
                connection.execute(schema)
            else:
                actual = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE name=? AND type='table'", (table,),
                ).fetchone()[0]
                if schema == MANUAL_METER_BINDING_SCHEMA and actual == _MANUAL_METER_BINDING_SCHEMA_WITHOUT_DISPLACED:
                    connection.execute(f'ALTER TABLE {table} ADD COLUMN {_DISPLACED_SOURCES_COLUMN}')
                elif actual != schema:
                    raise HouseholdError('Incompatible household meter schema: ' + table)
            if connection.execute(f'PRAGMA foreign_key_check({table})').fetchone():
                raise HouseholdError('Invalid household meter ownership: ' + table)
        if connection.execute('SELECT 1 FROM household_write_scope').fetchone() is not None:
            raise HouseholdError('Persisted household write scope is invalid')
        for table, schema in _TERMINAL_SCHEMAS.items():
            if table not in tables:
                connection.execute(schema)
            else:
                actual = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE name=? AND type='table'", (table,),
                ).fetchone()[0]
                if actual != schema or connection.execute(f'PRAGMA foreign_key_check({table})').fetchone():
                    raise HouseholdError('Incompatible terminal settlement schema or data: ' + table)
        initialize_reporting_calendar(connection, tables)
        from db_household_migration import initialize as initialize_migration
        initialize_migration(connection)
        from db_utility_configuration import initialize as initialize_configuration
        from db_utility_configuration import initialize_catalogue_meters
        initialize_configuration(connection)
        initialize_catalogue_meters(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _guards(connection: sqlite3.Connection) -> None:
    def allowed(ref: str, purposes: tuple[str, ...]) -> str:
        values = ','.join("'" + purpose + "'" for purpose in purposes)
        return f"EXISTS(SELECT 1 FROM household_write_scope w WHERE w.household_id={ref}.household_id AND w.month={ref}.month AND w.service_id={ref}.service_id AND w.purpose IN ({values}))"

    matrix = (
        ('charges', 'INSERT', ('period_save',), '1'),
        ('charges', 'UPDATE', ('correction',), 'OLD.calculated IS NOT NEW.calculated'),
        ('charge_lines', 'INSERT', ('period_save', 'correction'), '1'),
        ('charge_lines', 'UPDATE', ('correction',), '1'),
        ('charge_lines', 'DELETE', ('correction',), '1'),
        ('charge_inputs', 'INSERT', ('period_save',), '1'),
        ('charge_provenance', 'INSERT', ('period_save',), '1'),
        ('charge_provenance', 'UPDATE', ('correction',), '1'),
    )
    for table, operation, purposes, condition in matrix:
        refs = ('OLD', 'NEW') if operation == 'UPDATE' else (('OLD',) if operation == 'DELETE' else ('NEW',))
        predicate = f"({condition}) AND NOT (" + ' AND '.join(allowed(ref, purposes) for ref in refs) + ')'
        _trigger(connection, f'household_scope_{table}_{operation.lower()}', table, operation, predicate, 'Exact household write scope required')
    for table in ('charge_lines', 'charge_provenance'):
        identity = ' OR '.join(f'OLD.{field} IS NOT NEW.{field}' for field in ('household_id', 'month', 'service_id'))
        _trigger(connection, f'household_identity_{table}', table, 'UPDATE', identity, 'Saved child identity is immutable')
    for table, operations in (('charge_inputs', ('UPDATE', 'DELETE')), ('charge_provenance', ('DELETE',))):
        for operation in operations:
            _trigger(connection, f'household_immutable_{table}_{operation.lower()}', table, operation, '1', 'Saved inputs and provenance are immutable')
    for table in ('payments', 'payment_reversals', 'adjustments', 'adjustment_reversals', 'skips', 'skip_reversals'):
        for operation in ('UPDATE', 'DELETE'):
            _trigger(connection, f'household_immutable_{table}_{operation.lower()}', table, operation, '1', 'Financial history is immutable')
    for table, field, source, key in (
        ('accounts', 'supplier_account_id', 'supplier_accounts', 'supplier_account_id'),
        ('assignments', 'submission_supplier_account_id', 'supplier_accounts', 'supplier_account_id'),
        ('component_bindings', 'stream_id', 'streams', 'stream_id'),
        ('stream_collection', 'stream_id', 'streams', 'stream_id'),
        ('charges', 'payment_supplier_account_id', 'supplier_accounts', 'supplier_account_id'),
        ('charges', 'submission_supplier_account_id', 'supplier_accounts', 'supplier_account_id'),
    ):
        for operation in ('INSERT', 'UPDATE'):
            predicate = f'EXISTS(SELECT 1 FROM metering_{source} s WHERE s.{key}=NEW.{field} AND s.household_id<>NEW.household_id)'
            _trigger(connection, f'household_owner_{table}_{field}_{operation.lower()}', table, operation, predicate, 'Foreign household reference')
    for operation in ('INSERT', 'UPDATE'):
        _trigger(connection, f'household_payment_source_{operation.lower()}', 'payments', operation,
                 'NEW.source_month IS NOT NULL AND EXISTS(SELECT 1 FROM household_charges c WHERE c.household_id=NEW.household_id AND c.month=NEW.source_month AND c.service_id=NEW.source_service_id AND c.account_id<>NEW.account_id)', 'Payment account differs from charge')
    _trigger(connection, 'household_service_catalog_identity', 'services', 'UPDATE',
             'OLD.catalog_service_id IS NOT NULL AND OLD.catalog_service_id IS NOT NEW.catalog_service_id',
             'Subscription catalogue identity is immutable')
    frozen = ('household_id', 'month', 'service_id', 'account_id', 'plan_id', 'provider_id', 'billing_method', 'catalog_service_id', 'assignment_month', 'preset_key', 'preset_version', 'title', 'payment_account_text', 'submission_account_text', 'payment_supplier_account_id', 'submission_supplier_account_id', 'obligation_basis')
    _trigger(connection, 'household_charge_identity', 'charges', 'UPDATE', ' OR '.join(f'OLD.{field} IS NOT NEW.{field}' for field in frozen), 'Saved charge identity is immutable')
    _trigger(connection, 'household_charge_delete', 'charges', 'DELETE', '1', 'Saved charges cannot be deleted')
    for table, columns in (
        ('periods', 'household_id,month DESC'), ('charges', 'household_id,service_id,month DESC'),
        ('payments', 'household_id,account_id,effective_month'), ('adjustments', 'household_id,account_id,effective_month'),
        ('assignments', 'household_id,service_id,effective_month DESC'), ('activity', 'household_id,service_id,effective_month DESC'),
    ):
        connection.execute(f'CREATE INDEX household_index_{table} ON household_{table}({columns})')
