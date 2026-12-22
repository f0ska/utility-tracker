"""Additive configuration metadata. Every write uses the caller's transaction.

Legacy projections are explicitly marked; repaired/explicit rows are never silently
replaced by compatibility writes. Financial and physical lifecycle facts stay with
those tables' existing owners.
"""
import json
import sqlite3

from core.households import HouseholdError, imported_register_number
from core.service_catalogue import zone_role
from core.service_presets import built_in_service_type_key

TABLES = {
    'utility_configuration_schema_versions': 'version INTEGER PRIMARY KEY CHECK(version=2)',
    'utility_catalog_services': "catalog_service_id TEXT PRIMARY KEY NOT NULL CHECK(trim(catalog_service_id)<>''), title TEXT NOT NULL CHECK(trim(title)<>''), revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0), archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))",
    'utility_provider_services': 'provider_id TEXT NOT NULL REFERENCES metering_suppliers(supplier_id), catalog_service_id TEXT NOT NULL REFERENCES utility_catalog_services(catalog_service_id), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0), PRIMARY KEY(provider_id,catalog_service_id)',
    'utility_service_types': "service_type_id TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, measurement_kind TEXT NOT NULL CHECK(measurement_kind IN ('energy','volume','count','none')), revision INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1))",
    'utility_provider_offerings': 'offering_id TEXT PRIMARY KEY NOT NULL, provider_id TEXT NOT NULL REFERENCES metering_suppliers(supplier_id), service_type_id TEXT NOT NULL REFERENCES utility_service_types(service_type_id), revision INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), UNIQUE(provider_id,service_type_id)',
    'utility_plan_metadata': "plan_id TEXT PRIMARY KEY REFERENCES household_plans(plan_id), provider_id TEXT REFERENCES metering_suppliers(supplier_id), catalog_service_id TEXT REFERENCES utility_catalog_services(catalog_service_id), service_type_id TEXT REFERENCES utility_service_types(service_type_id), offering_id TEXT REFERENCES utility_provider_offerings(offering_id), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), revision INTEGER NOT NULL DEFAULT 0",
    'utility_plan_roles': 'plan_id TEXT NOT NULL REFERENCES utility_plan_metadata(plan_id), role_key TEXT NOT NULL, title TEXT NOT NULL, unit TEXT NOT NULL, PRIMARY KEY(plan_id,role_key)',
    'utility_connections': 'connection_id TEXT PRIMARY KEY NOT NULL, household_id TEXT NOT NULL REFERENCES metering_households(household_id), service_type_id TEXT NOT NULL REFERENCES utility_service_types(service_type_id), UNIQUE(household_id,service_type_id)',
    'utility_agreements': "service_id TEXT PRIMARY KEY REFERENCES household_services(service_id), household_id TEXT NOT NULL REFERENCES metering_households(household_id), connection_id TEXT REFERENCES utility_connections(connection_id), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), revision INTEGER NOT NULL DEFAULT 0",
    'utility_assignment_metadata': "household_id TEXT NOT NULL, service_id TEXT NOT NULL REFERENCES utility_agreements(service_id), effective_month TEXT NOT NULL, offering_id TEXT REFERENCES utility_provider_offerings(offering_id), account_id TEXT NOT NULL REFERENCES household_accounts(account_id), plan_id TEXT REFERENCES household_plans(plan_id), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), PRIMARY KEY(household_id,service_id,effective_month), FOREIGN KEY(household_id,service_id,effective_month) REFERENCES household_assignments(household_id,service_id,effective_month)",
    'utility_activity_metadata': "household_id TEXT NOT NULL, service_id TEXT NOT NULL REFERENCES utility_agreements(service_id), effective_month TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), PRIMARY KEY(household_id,service_id,effective_month), FOREIGN KEY(household_id,service_id,effective_month) REFERENCES household_activity(household_id,service_id,effective_month)",
    'utility_account_metadata': "account_id TEXT PRIMARY KEY REFERENCES household_accounts(account_id), household_id TEXT NOT NULL REFERENCES metering_households(household_id), supplier_account_id TEXT REFERENCES metering_supplier_accounts(supplier_account_id), provider_id TEXT REFERENCES metering_suppliers(supplier_id), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit'))",
    'utility_meter_metadata': "stream_id TEXT PRIMARY KEY REFERENCES metering_streams(stream_id), household_id TEXT NOT NULL REFERENCES metering_households(household_id), service_type_id TEXT REFERENCES utility_service_types(service_type_id), name TEXT NOT NULL, origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), revision INTEGER NOT NULL DEFAULT 0",
    'utility_meter_capabilities': 'stream_id TEXT NOT NULL REFERENCES utility_meter_metadata(stream_id), channel_id TEXT NOT NULL, unit TEXT NOT NULL, PRIMARY KEY(stream_id,channel_id), FOREIGN KEY(stream_id,channel_id) REFERENCES metering_channels(stream_id,channel_id)',
    'utility_measurement_bindings': "household_id TEXT NOT NULL, service_id TEXT NOT NULL REFERENCES utility_agreements(service_id), component_key TEXT NOT NULL, effective_month TEXT NOT NULL, role_key TEXT NOT NULL, operation TEXT NOT NULL CHECK(operation IN ('single','SUM')), origin TEXT NOT NULL CHECK(origin IN ('legacy','explicit')), PRIMARY KEY(service_id,component_key,effective_month)",
    'utility_source_terms': 'service_id TEXT NOT NULL, component_key TEXT NOT NULL, effective_month TEXT NOT NULL, stream_id TEXT NOT NULL, channel_id TEXT NOT NULL, PRIMARY KEY(service_id,component_key,effective_month,stream_id,channel_id), FOREIGN KEY(service_id,component_key,effective_month) REFERENCES utility_measurement_bindings(service_id,component_key,effective_month), FOREIGN KEY(stream_id,channel_id) REFERENCES metering_channels(stream_id,channel_id)',
    'utility_compatibility_issues': 'owner_kind TEXT NOT NULL, owner_id TEXT NOT NULL, code TEXT NOT NULL, PRIMARY KEY(owner_kind,owner_id,code)',
}

_CUTOFF = """cutoff_month TEXT NOT NULL CHECK(
    cutoff_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'
    AND substr(cutoff_month,1,4) BETWEEN '0001' AND '9999'
    AND substr(cutoff_month,6,2) BETWEEN '01' AND '12'
    AND cutoff_month <> '0001-01')"""
AVAILABILITY_TABLES = {
    'utility_provider_cutoffs': (
        'provider_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_suppliers(supplier_id), ' + _CUTOFF
    ),
    'utility_provider_service_cutoffs': (
        'provider_id TEXT NOT NULL, catalog_service_id TEXT NOT NULL, ' + _CUTOFF
        + ', PRIMARY KEY(provider_id,catalog_service_id), FOREIGN KEY(provider_id,catalog_service_id)'
        ' REFERENCES utility_provider_services(provider_id,catalog_service_id)'
    ),
}

_BUILT_INS = (
    ('electricity', 'Електрика', 'energy'), ('gas', 'Газ', 'volume'),
    ('cold_water', 'Холодна вода', 'volume'), ('waste', 'Вивіз сміття', 'none'),
)


def initialized(conn: sqlite3.Connection) -> bool:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    present = names & TABLES.keys()
    if not present:
        return False
    if present != TABLES.keys() or tuple(r[0] for r in conn.execute('SELECT version FROM utility_configuration_schema_versions')) != (2,):
        raise HouseholdError('Unsupported or incomplete utility configuration schema; regeneration required')
    for name, definition in TABLES.items():
        actual = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()[0]
        if actual != f'CREATE TABLE {name} ({definition})':
            raise HouseholdError('Incompatible utility configuration table: ' + name)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE tbl_name=? AND type IN ('trigger','index') AND sql IS NOT NULL", (name,)).fetchone():
            raise HouseholdError('Incompatible utility configuration guards: ' + name)
    return True


def availability_initialized(conn: sqlite3.Connection) -> bool:
    actual = dict(conn.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
    present = actual.keys() & AVAILABILITY_TABLES.keys()
    if not present:
        return False
    if present != AVAILABILITY_TABLES.keys():
        raise HouseholdError('Incomplete provider availability schema')
    for name, definition in AVAILABILITY_TABLES.items():
        if actual[name] != f'CREATE TABLE {name} ({definition})':
            raise HouseholdError('Incompatible provider availability table: ' + name)
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE tbl_name=? AND type IN ('trigger','index') AND sql IS NOT NULL",
            (name,),
        ).fetchone():
            raise HouseholdError('Incompatible provider availability guards: ' + name)
    return True


def _transaction(conn):
    if not conn.in_transaction:
        raise HouseholdError('Utility configuration requires caller transaction')


def initialize(conn: sqlite3.Connection) -> None:
    _transaction(conn)
    configuration_exists = initialized(conn)
    availability_exists = availability_initialized(conn)
    if availability_exists and not configuration_exists:
        raise HouseholdError('Provider availability requires utility configuration')
    if not configuration_exists:
        for name, definition in TABLES.items():
            conn.execute(f'CREATE TABLE {name} ({definition})')
        conn.execute('INSERT INTO utility_configuration_schema_versions VALUES (2)')
    if not availability_exists:
        for name, definition in AVAILABILITY_TABLES.items():
            conn.execute(f'CREATE TABLE {name} ({definition})')
    if configuration_exists:
        return
    if conn.execute(
        "SELECT 1 FROM normalized_state WHERE key='database_origin' AND value='household_catalogue'",
    ).fetchone() is None:
        for identity, title, kind in _BUILT_INS:
            conn.execute('INSERT OR IGNORE INTO utility_service_types(service_type_id,title,measurement_kind) VALUES (?,?,?)', (identity, title, kind))
        backfill(conn)


CATALOGUE_METER_TABLE = 'utility_catalogue_meters'
_CATALOGUE_METER_SCHEMA = (
    'CREATE TABLE utility_catalogue_meters (stream_id TEXT PRIMARY KEY NOT NULL REFERENCES metering_streams, '
    'catalog_service_id TEXT NOT NULL REFERENCES utility_catalog_services)'
)


def catalogue_preset_role(role: str) -> str:
    number = imported_register_number(role)
    if number is None:
        raise HouseholdError('Unsupported catalogue register upgrade role')
    return zone_role('meter', int(number))


def catalogue_preset_signature(signature: str) -> str:
    if not signature.startswith('{'):
        return signature
    structure = json.loads(signature)
    structure['channels'] = sorted((catalogue_preset_role(role), unit) for role, unit in structure['channels'])
    structure['components'] = [
        (key, kind, unit, catalogue_preset_role(role) if role is not None else None)
        for key, kind, unit, role in structure['components']
    ]
    return json.dumps(structure, sort_keys=True, separators=(',', ':'))


def initialize_catalogue_meters(conn: sqlite3.Connection) -> None:
    _transaction(conn)
    row = conn.execute(
        'SELECT sql FROM sqlite_master WHERE name=? AND type=?', (CATALOGUE_METER_TABLE, 'table'),
    ).fetchone()
    if row is None:
        conn.execute(_CATALOGUE_METER_SCHEMA)
        upgrade_catalogue_registers(conn)
    elif row[0] != _CATALOGUE_METER_SCHEMA:
        raise HouseholdError('Incompatible catalogue meter schema')
    if conn.execute(f'PRAGMA foreign_key_check({CATALOGUE_METER_TABLE})').fetchone():
        raise HouseholdError('Invalid catalogue meter identity')


def upgrade_catalogue_registers(conn: sqlite3.Connection) -> None:
    _transaction(conn)
    links: dict[str, set[str]] = {}
    for stream, service in conn.execute(
        'SELECT DISTINCT t.stream_id,s.catalog_service_id FROM utility_source_terms t '
        'JOIN household_services s USING(service_id) JOIN metering_streams m USING(stream_id) '
        'WHERE s.catalog_service_id IS NOT NULL AND s.household_id=m.household_id',
    ):
        links.setdefault(stream, set()).add(service)
    for stream, services in links.items():
        if len(services) != 1:
            raise HouseholdError('Ambiguous catalogue meter identity')
        service, = services
        stored = conn.execute('SELECT catalog_service_id FROM utility_catalogue_meters WHERE stream_id=?', (stream,)).fetchone()
        if stored is not None:
            if stored[0] != service:
                raise HouseholdError('Conflicting catalogue meter identity')
            continue
        channels = dict(conn.execute('SELECT channel_id,role FROM metering_channels WHERE stream_id=?', (stream,)))
        shape = (len(channels), set(channels.values()))
        if shape in ((1, {'main'}), (2, {'night', 'day'})):
            conn.executemany('UPDATE metering_channels SET role=? WHERE stream_id=? AND channel_id=?',
                             [(imported_register_number(role), stream, channel) for channel, role in channels.items()])
        elif shape not in ((1, {'1'}), (2, {'1', '2'})):
            raise HouseholdError('Unsupported catalogue register upgrade shape')
        conn.execute('INSERT INTO utility_catalogue_meters VALUES (?,?)', (stream, service))

    for plan, signature in conn.execute(
        'SELECT plan_id,structure_signature FROM household_plans JOIN utility_plan_metadata USING(plan_id) '
        'WHERE catalog_service_id IS NOT NULL',
    ).fetchall():
        components = conn.execute(
            'SELECT component_key,channel_role FROM household_plan_components WHERE plan_id=? AND channel_role IS NOT NULL',
            (plan,),
        ).fetchall()
        if not components or all(':' in role for _, role in components):
            continue
        for key, role in components:
            conn.execute('UPDATE household_plan_components SET channel_role=? WHERE plan_id=? AND component_key=?',
                         (catalogue_preset_role(role), plan, key))
        for role in {role for _, role in components}:
            conn.execute('UPDATE utility_plan_roles SET role_key=? WHERE plan_id=? AND role_key=?',
                         (catalogue_preset_role(role), plan, role))
        conn.execute('UPDATE household_plans SET structure_signature=? WHERE plan_id=?',
                     (catalogue_preset_signature(signature), plan))

    for service, component, month, role in conn.execute(
        'SELECT b.service_id,b.component_key,b.effective_month,b.role_key FROM utility_measurement_bindings b '
        'JOIN household_services s USING(service_id) WHERE s.catalog_service_id IS NOT NULL',
    ).fetchall():
        if ':' not in role:
            conn.execute(
                'UPDATE utility_measurement_bindings SET role_key=? '
                'WHERE service_id=? AND component_key=? AND effective_month=?',
                (catalogue_preset_role(role), service, component, month),
            )


def _issue(conn, kind, identity, code):
    conn.execute('INSERT OR IGNORE INTO utility_compatibility_issues VALUES (?,?,?)', (kind, identity, code))


def _offering(conn, provider, type_id):
    if provider is None or type_id is None:
        return None
    found = conn.execute('SELECT offering_id FROM utility_provider_offerings WHERE provider_id=? AND service_type_id=?', (provider, type_id)).fetchone()
    if found:
        return found[0]
    # Length framing avoids collisions even for user-controlled opaque identities.
    identity = f'legacy-offering:{len(provider)}:{provider}{type_id}'
    conn.execute('INSERT INTO utility_provider_offerings(offering_id,provider_id,service_type_id) VALUES (?,?,?)', (identity, provider, type_id))
    return identity


def _project(conn, table, keys, values, *, replace=False):
    """Fill missing, or update one authorized legacy projection; protect repairs."""
    fields = tuple(keys) + tuple(values)
    old = conn.execute(f'SELECT {",".join(values)},origin FROM {table} WHERE ' + ' AND '.join(f'{k}=?' for k in keys), tuple(keys.values())).fetchone()
    if old is None:
        conn.execute(f'INSERT INTO {table} ({",".join(fields)},origin) VALUES ({",".join("?" for _ in fields)},?)', (*keys.values(), *values.values(), 'legacy'))
    elif tuple(old[:-1]) != tuple(values.values()) and replace:
        if old[-1] != 'legacy':
            raise HouseholdError('Legacy write conflicts with explicit utility configuration')
        conn.execute(f'UPDATE {table} SET ' + ','.join(f'{k}=?' for k in values) + ' WHERE ' + ' AND '.join(f'{k}=?' for k in keys), (*values.values(), *keys.values()))


def sync_account(conn, account_id):
    _transaction(conn)
    row = conn.execute('SELECT a.household_id,a.supplier_account_id,s.supplier_id FROM household_accounts a LEFT JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.account_id=?', (account_id,)).fetchone()
    if row:
        _project(conn, 'utility_account_metadata', {'account_id': account_id}, dict(zip(('household_id', 'supplier_account_id', 'provider_id'), row)))
        if row[1] is None:
            _issue(conn, 'account', account_id, 'unlinked-personal-account')


def sync_plan(conn, plan_id, *, type_id=None, copy_from=None):
    _transaction(conn)
    if not copy_from and conn.execute("SELECT 1 FROM utility_plan_metadata WHERE plan_id=? AND origin='explicit'", (plan_id,)).fetchone():
        return
    if type_id is None:
        types = {built_in_service_type_key(r[0], r[1]) for r in conn.execute('SELECT DISTINCT preset_key,preset_version FROM household_services s JOIN household_assignments a USING(household_id,service_id) WHERE a.plan_id=?', (plan_id,))}
        type_id = next(iter(types)) if len(types) == 1 and None not in types else None
        if not types:
            existing = conn.execute("SELECT service_type_id FROM utility_plan_metadata WHERE plan_id=? AND origin='legacy'", (plan_id,)).fetchone()
            if existing:
                type_id = existing[0]
    provider = conn.execute('SELECT supplier_id FROM household_plans WHERE plan_id=?', (plan_id,)).fetchone()[0]
    source = conn.execute('SELECT provider_id,catalog_service_id,service_type_id,offering_id,origin FROM utility_plan_metadata WHERE plan_id=?', (copy_from,)).fetchone() if copy_from else None
    if source:
        conn.execute('INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,service_type_id,offering_id,origin) VALUES (?,?,?,?,?,?)', (plan_id, *source))
        conn.execute('INSERT INTO utility_plan_roles SELECT ?,role_key,title,unit FROM utility_plan_roles WHERE plan_id=?', (plan_id, copy_from))
        return
    offering = _offering(conn, provider, type_id)
    _project(conn, 'utility_plan_metadata', {'plan_id': plan_id}, {'provider_id': provider, 'service_type_id': type_id, 'offering_id': offering})
    # A once-unbound legacy plan may gain a type only through explicit use.
    old = conn.execute('SELECT service_type_id,origin FROM utility_plan_metadata WHERE plan_id=?', (plan_id,)).fetchone()
    if old[1] == 'legacy' and old[0] is None and type_id is not None:
        conn.execute('UPDATE utility_plan_metadata SET service_type_id=?,offering_id=? WHERE plan_id=?', (type_id, offering, plan_id))
    elif old[0] != type_id and type_id is not None:
        _issue(conn, 'plan', plan_id, 'conflicting-service-types')
    if type_id is None:
        _issue(conn, 'plan', plan_id, 'unresolved-service-type')
    if provider is None:
        _issue(conn, 'plan', plan_id, 'unknown-provider')
    for role, unit in conn.execute('SELECT DISTINCT channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND channel_role IS NOT NULL', (plan_id,)):
        if unit:
            conn.execute('INSERT OR IGNORE INTO utility_plan_roles VALUES (?,?,?,?)', (plan_id, role, role, unit))
        else:
            _issue(conn, 'plan', plan_id, 'unknown-measurement-unit')


def sync_stream(conn, stream_id):
    _transaction(conn)
    if conn.execute("SELECT 1 FROM utility_meter_metadata WHERE stream_id=? AND origin='explicit'", (stream_id,)).fetchone():
        return
    row = conn.execute('SELECT household_id FROM metering_streams WHERE stream_id=?', (stream_id,)).fetchone()
    types = {built_in_service_type_key(r[0], r[1]) for r in conn.execute('SELECT DISTINCT s.preset_key,s.preset_version FROM household_component_bindings b JOIN household_services s USING(household_id,service_id) WHERE b.stream_id=?', (stream_id,))}
    type_id = next(iter(types)) if len(types) == 1 and None not in types else None
    _project(conn, 'utility_meter_metadata', {'stream_id': stream_id}, {'household_id': row[0], 'service_type_id': type_id, 'name': ''})
    old = conn.execute('SELECT service_type_id,origin FROM utility_meter_metadata WHERE stream_id=?', (stream_id,)).fetchone()
    if old[0] is None and old[1] == 'legacy' and type_id:
        conn.execute('UPDATE utility_meter_metadata SET service_type_id=? WHERE stream_id=?', (type_id, stream_id))
    elif old[0] != type_id and type_id is not None:
        _issue(conn, 'meter', stream_id, 'conflicting-service-types')
    if type_id is None:
        _issue(conn, 'meter', stream_id, 'unresolved-service-type')
    conn.execute('INSERT OR IGNORE INTO utility_meter_capabilities SELECT stream_id,channel_id,unit FROM metering_channels WHERE stream_id=?', (stream_id,))


def _project_legacy_assignment(conn, household_id, service_id, month, account, plan, provider, type_id, *, replace):
    sync_account(conn, account)
    linked = conn.execute('SELECT provider_id FROM utility_account_metadata WHERE account_id=?', (account,)).fetchone()[0]
    if provider is not None and linked is not None and provider != linked:
        _issue(conn, 'agreement', service_id, 'conflicting-provider')
        offering = None
    else:
        offering = _offering(conn, provider if provider is not None else linked, type_id)
    if offering is None:
        _issue(conn, 'agreement', service_id, 'unknown-provider')
    _project(conn, 'utility_assignment_metadata',
             {'household_id': household_id, 'service_id': service_id, 'effective_month': month},
             {'offering_id': offering, 'account_id': account, 'plan_id': plan}, replace=replace)


def sync_legacy_assignment_boundary(conn, household_id, service_id, month, account_id, plan_id):
    """Refresh only the preset assignment whose payment account changed."""
    _transaction(conn)
    preset = conn.execute(
        'SELECT preset_key,preset_version FROM household_services WHERE household_id=? AND service_id=?',
        (household_id, service_id),
    ).fetchone()
    provider = conn.execute('SELECT supplier_id FROM household_plans WHERE plan_id=?', (plan_id,)).fetchone()[0]
    _project_legacy_assignment(conn, household_id, service_id, month, account_id, plan_id, provider,
                               built_in_service_type_key(*preset), replace=True)


def sync_service(conn, household_id, service_id, *, mutation='fill', effective_month=None):
    _transaction(conn)
    explicit = conn.execute("SELECT 1 FROM utility_agreements WHERE service_id=? AND origin='explicit'", (service_id,)).fetchone()
    if explicit:
        if mutation == 'activity':
            row = conn.execute('SELECT active FROM household_activity WHERE household_id=? AND service_id=? AND effective_month=?', (household_id, service_id, effective_month)).fetchone()
            if row is None:
                raise HouseholdError('Missing explicit activity boundary')
            conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,?,'explicit') ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=excluded.active", (household_id, service_id, effective_month, row[0]))
            return
        if mutation != 'fill':
            raise HouseholdError('Explicit agreement requires utility configuration command')
        return
    row = conn.execute('SELECT preset_key,preset_version FROM household_services WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone()
    type_id = built_in_service_type_key(*row)
    connection_id = None
    if type_id:
        connection_id = f'legacy-connection:{len(household_id)}:{household_id}{type_id}'
        conn.execute('INSERT OR IGNORE INTO utility_connections VALUES (?,?,?)', (connection_id, household_id, type_id))
        connection_id = conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?', (household_id, type_id)).fetchone()[0]
    else:
        _issue(conn, 'agreement', service_id, 'unresolved-service-type')
    _project(conn, 'utility_agreements', {'service_id': service_id}, {'household_id': household_id, 'connection_id': connection_id})
    for month, account, plan, provider in conn.execute('SELECT a.effective_month,a.account_id,a.plan_id,p.supplier_id FROM household_assignments a JOIN household_plans p USING(plan_id) WHERE a.household_id=? AND a.service_id=?', (household_id, service_id)):
        sync_plan(conn, plan)
        _project_legacy_assignment(conn, household_id, service_id, month, account, plan, provider,
                                   type_id, replace=mutation == 'assignment' and month == effective_month)
    for month, active in conn.execute('SELECT effective_month,active FROM household_activity WHERE household_id=? AND service_id=?', (household_id, service_id)):
        _project(conn, 'utility_activity_metadata', {'household_id': household_id, 'service_id': service_id, 'effective_month': month}, {'active': active}, replace=mutation == 'activity' and month == effective_month)
    boundary = conn.execute('SELECT min(effective_month) FROM household_assignments WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone()[0]
    if boundary is None:
        _issue(conn, 'agreement', service_id, 'missing-assignment')
        return
    if mutation == 'bindings':
        if conn.execute("SELECT 1 FROM utility_measurement_bindings WHERE service_id=? AND origin='explicit'", (service_id,)).fetchone():
            raise HouseholdError('Legacy write conflicts with explicit measurement configuration')
        conn.execute('DELETE FROM utility_source_terms WHERE service_id=?', (service_id,))
        conn.execute('DELETE FROM utility_measurement_bindings WHERE service_id=?', (service_id,))
    for component, stream, channel, role in conn.execute('SELECT b.component_key,b.stream_id,b.channel_id,p.channel_role FROM household_component_bindings b JOIN household_assignments a USING(household_id,service_id) JOIN household_plan_components p ON p.plan_id=a.plan_id AND p.component_key=b.component_key WHERE b.household_id=? AND b.service_id=? AND a.effective_month=?', (household_id, service_id, boundary)):
        sync_stream(conn, stream)
        found = conn.execute('SELECT 1 FROM utility_measurement_bindings WHERE service_id=? AND component_key=? AND effective_month=?', (service_id, component, boundary)).fetchone()
        if not found:
            conn.execute("INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,'single','legacy')", (household_id, service_id, component, boundary, role))
            conn.execute('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)', (service_id, component, boundary, stream, channel))


def backfill(conn):
    _transaction(conn)
    for (account,) in conn.execute('SELECT account_id FROM household_accounts'):
        sync_account(conn, account)
    for (plan,) in conn.execute('SELECT plan_id FROM household_plans'):
        sync_plan(conn, plan)
    for household, service in conn.execute('SELECT household_id,service_id FROM household_services'):
        sync_service(conn, household, service)
    for (stream,) in conn.execute('SELECT stream_id FROM metering_streams'):
        sync_stream(conn, stream)


def write_assignment_boundary(conn, household_id, service_id, month, offering_id, account_id, plan_id):
    _transaction(conn)
    conn.execute("""INSERT INTO utility_assignment_metadata VALUES (?,?,?,?,?,?,'explicit')
        ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET
        offering_id=excluded.offering_id,account_id=excluded.account_id,plan_id=excluded.plan_id""",
        (household_id, service_id, month, offering_id, account_id, plan_id))


def write_measurement_boundary(conn, household_id, service_id, month, bindings):
    _transaction(conn)
    for binding in bindings:
        conn.execute('DELETE FROM utility_source_terms WHERE service_id=? AND component_key=? AND effective_month=?', (service_id, binding.component_key, month))
        conn.execute("""INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,?,'explicit')
            ON CONFLICT(service_id,component_key,effective_month) DO UPDATE SET
            role_key=excluded.role_key,operation=excluded.operation,origin='explicit'""",
            (household_id, service_id, binding.component_key, month, binding.role_key, binding.operation))
        conn.executemany('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)',
            [(service_id, binding.component_key, month, source.stream_id, source.channel_id) for source in binding.sources])
