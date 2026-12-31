"""Inventory retained source facts, schema, and available destination identities."""
import sqlite3

import db_utility_configuration
from adapters.household_migration.encoding import encode_json
from adapters.household_migration.rows import read_rows, schema_version, table_payload
from adapters.household_migration.schema import (
    read_schema,
    select_supported_schema,
)
from adapters.provider_availability import list_cutoffs
from adapters.sqlite_metering import SQLiteMetering
from core.household_migration.encoding import canonical_digest
from core.household_migration.families import (
    DISPLACED_ACCOUNT_TABLE,
    HOUSEHOLD_ARCHIVE_TABLE,
    MIGRATION_FAMILIES,
    OPTIONAL_TARGET_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    REPORTING_CALENDAR_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
)
from core.household_migration.records import (
    MigrationError,
    MigrationStreamSnapshot,
    SavedEndpoint,
    SavedMeteredLine,
    SourceChannel,
    SourceComponent,
    SourceInventory,
    SourceService,
    TableInventory,
    TargetIdentity,
)


def _configuration_occupancy(rows):
    """Classify the finite extension population, rejecting broken owner evidence."""
    occupied = set()

    def indexed(table, keys):
        return {tuple(row[key] for key in keys): row for row in rows[table]}

    def owner(table, key, owners, identity, *, household=None):
        found = owners.get(identity)
        if found is None or (household is not None and found['household_id'] != household):
            raise MigrationError(f'{table} {key!r}: missing or mismatched owner {identity!r}')
        return found

    households = indexed('metering_households', ('household_id',))
    streams = indexed('metering_streams', ('stream_id',))
    channels = indexed('metering_channels', ('stream_id', 'channel_id'))
    services = indexed('household_services', ('service_id',))
    accounts = indexed('household_accounts', ('account_id',))
    plans = indexed('household_plans', ('plan_id',))
    connections = indexed('utility_connections', ('connection_id',))
    agreements = indexed('utility_agreements', ('service_id',))
    meters = indexed('utility_meter_metadata', ('stream_id',))
    bindings = indexed('utility_measurement_bindings', ('service_id', 'component_key', 'effective_month'))
    types = indexed('utility_service_types', ('service_type_id',))
    providers = indexed('metering_suppliers', ('supplier_id',))
    catalog = indexed('utility_catalog_services', ('catalog_service_id',))
    offerings = indexed('utility_provider_offerings', ('offering_id',))
    plan_metadata = indexed('utility_plan_metadata', ('plan_id',))
    for row in rows['utility_provider_services']:
        key = (row['provider_id'], row['catalog_service_id'])
        owner('utility_provider_services', key, providers, (row['provider_id'],))
        owner('utility_provider_services', key, catalog, (row['catalog_service_id'],))
    for row in rows['household_services']:
        if row['catalog_service_id'] is not None:
            owner('household_services', row['service_id'], catalog, (row['catalog_service_id'],))
    for row in rows['utility_provider_offerings']:
        owner('utility_provider_offerings', row['offering_id'], providers, (row['provider_id'],))
        owner('utility_provider_offerings', row['offering_id'], types, (row['service_type_id'],))
    for row in rows['utility_plan_metadata']:
        owner('utility_plan_metadata', row['plan_id'], plans, (row['plan_id'],))
        if row['provider_id'] is not None:
            owner('utility_plan_metadata', row['plan_id'], providers, (row['provider_id'],))
        if row['catalog_service_id'] is not None:
            owner('utility_plan_metadata', row['plan_id'], catalog, (row['catalog_service_id'],))
        if row['service_type_id'] is not None:
            owner('utility_plan_metadata', row['plan_id'], types, (row['service_type_id'],))
        if row['offering_id'] is not None:
            owner('utility_plan_metadata', row['plan_id'], offerings, (row['offering_id'],))
    for row in rows['utility_plan_roles']:
        owner('utility_plan_roles', (row['plan_id'], row['role_key']), plan_metadata, (row['plan_id'],))
    for row in rows['utility_connections']:
        owner('utility_connections', row['connection_id'], households, (row['household_id'],))
        owner('utility_connections', row['connection_id'], types, (row['service_type_id'],))
        occupied.add(row['household_id'])
    for row in rows['utility_agreements']:
        key = row['service_id']
        owner('utility_agreements', key, services, (key,), household=row['household_id'])
        if row['connection_id'] is not None:
            owner('utility_agreements', key, connections, (row['connection_id'],), household=row['household_id'])
        occupied.add(row['household_id'])
    for table, legacy in (('utility_assignment_metadata', 'household_assignments'), ('utility_activity_metadata', 'household_activity')):
        parents = indexed(legacy, ('household_id', 'service_id', 'effective_month'))
        for row in rows[table]:
            key = (row['household_id'], row['service_id'], row['effective_month'])
            owner(table, key, parents, key)
            owner(table, key, agreements, (row['service_id'],), household=row['household_id'])
            if table == 'utility_assignment_metadata':
                owner(table, key, accounts, (row['account_id'],), household=row['household_id'])
                if row['plan_id'] is not None:
                    owner(table, key, plans, (row['plan_id'],))
            occupied.add(row['household_id'])
    for row in rows['utility_account_metadata']:
        owner('utility_account_metadata', row['account_id'], accounts, (row['account_id'],), household=row['household_id'])
        occupied.add(row['household_id'])
    for row in rows['utility_meter_metadata']:
        owner('utility_meter_metadata', row['stream_id'], streams, (row['stream_id'],), household=row['household_id'])
        if row['origin'] == 'explicit':
            occupied.add(row['household_id'])
        elif row['origin'] != 'legacy':
            raise MigrationError(f"utility_meter_metadata {row['stream_id']!r}: unsupported origin")
    for row in rows['utility_meter_capabilities']:
        key = (row['stream_id'], row['channel_id'])
        owner('utility_meter_capabilities', key, meters, (row['stream_id'],))
        channel = owner('utility_meter_capabilities', key, channels, key)
        if channel['unit'] != row['unit']:
            raise MigrationError(f'utility_meter_capabilities {key!r}: channel unit mismatch')
    for row in rows['utility_measurement_bindings']:
        key = (row['service_id'], row['component_key'], row['effective_month'])
        owner('utility_measurement_bindings', key, agreements, (row['service_id'],), household=row['household_id'])
        occupied.add(row['household_id'])
    for row in rows['utility_source_terms']:
        key = (row['service_id'], row['component_key'], row['effective_month'])
        binding = owner('utility_source_terms', key, bindings, key)
        owner('utility_source_terms', key, channels, (row['stream_id'], row['channel_id']))
        owner('utility_source_terms', key, meters, (row['stream_id'],), household=binding['household_id'])
    roots = {'account': accounts, 'agreement': services, 'meter': meters, 'plan': plans}
    for row in rows['utility_compatibility_issues']:
        kind, identity = row['owner_kind'], row['owner_id']
        if kind not in roots:
            raise MigrationError(f'utility_compatibility_issues {(kind, identity)!r}: unknown owner kind')
        root = owner('utility_compatibility_issues', (kind, identity), roots[kind], (identity,))
        if kind in ('account', 'agreement') or (kind == 'meter' and root['origin'] == 'explicit'):
            occupied.add(root['household_id'])
    return occupied


def inventory(conn: sqlite3.Connection) -> SourceInventory:
    """Inventory every user table and every row; unknown schemas fail closed."""
    conn.row_factory = sqlite3.Row
    names = tuple(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))
    tables = []
    rowsets = {}
    for name in names:
        pk, rows = read_rows(conn, name)
        rowsets[name] = rows
        tables.append(TableInventory(name, pk, len(rows), canonical_digest(table_payload(rows)), read_schema(conn, name)))
    expected = set(SOURCE_FAMILIES) | set(TARGET_FAMILIES) | set(MIGRATION_FAMILIES) | set(UTILITY_CONFIGURATION_FAMILIES)
    try:
        has_cutoffs = db_utility_configuration.availability_initialized(conn)
        cutoffs = list_cutoffs(conn) if has_cutoffs else ()
    except ValueError as error:
        raise MigrationError('Invalid provider availability extension') from error
    if has_cutoffs:
        expected.update(PROVIDER_AVAILABILITY_FAMILIES)
        for name in PROVIDER_AVAILABILITY_FAMILIES:
            if conn.execute(f'PRAGMA foreign_key_check({name})').fetchone():
                raise MigrationError('Invalid provider availability ownership: ' + name)
    unknown = set(names) - expected - {HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES}
    if expected - set(names) or unknown:
        raise MigrationError(f'Unsupported table population: missing={sorted(expected-set(names))}, unknown={sorted(unknown)}')
    accepted_schema = select_supported_schema(tables)
    for name in (HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES):
        if name in rowsets:
            table = next(t for t in tables if t.name == name)
            if table.schema != dict(accepted_schema)[name]:
                raise MigrationError('Unsupported household extension schema: ' + name)
            if conn.execute(f'PRAGMA foreign_key_check({name})').fetchone():
                raise MigrationError('Invalid household extension ownership: ' + name)
    if schema_version(conn, 'utility_configuration_schema_versions') != 2:
        raise MigrationError('Unsupported utility configuration version')
    digest = canonical_digest(tuple((t.name, t.primary_key, table_payload(rowsets[t.name])) for t in tables if t.name in SOURCE_FAMILIES))
    services = []
    channels = tuple(SourceChannel(str(r['id']), r['key'], r['unit']) for r in rowsets['meter_channels'])
    for row in rowsets['utility_services']:
        key = row['key']
        components = tuple(SourceComponent(str(c['id']), c['charge_kind'], c['unit'], None if c['channel_id'] is None else str(c['channel_id']), tuple(sorted((rate['effective_from'], rate['value']) for rate in rowsets['tariff_rates'] if rate['component_id'] == c['id'])), c['title']) for c in rowsets['tariff_components'] if c['service_key'] == key and c['active'])
        ids = tuple(str(c['id']) for c in rowsets['meter_channels'] if c['service_key'] == key)
        charge_months = {c['period'] for c in rowsets['charges'] if c['service_key'] == key}
        months = charge_months | {c['period'] for c in rowsets['meter_readings'] if str(c['channel_id']) in ids}
        services.append(SourceService(key, row['account_key'], row['billing_mode'], row['catalog_mode'], components, ids, tuple(sorted(months)), min(charge_months, default=None)))
    snapshots = []
    for row in rowsets['metering_streams']:
        snap = SQLiteMetering._load(conn, row['stream_id'])
        saved = {r.month for e in snap.episodes for r in e.readings}
        saved.update(e.closing.month for e in snap.episodes if e.closing)
        present = any(e.closing is None for e in snap.episodes)
        snapshots.append(MigrationStreamSnapshot(snap.stream.stream_id, snap.stream.household_id, tuple(SourceChannel(c.channel_id, c.role, c.unit) for c in snap.stream.channels), tuple(sorted(saved)), True, present, tuple(sorted(e.opening.month for e in snap.episodes))))
    identities = [TargetIdentity('household', r['household_id'], r['household_id'], (r['name'], r['address'])) for r in rowsets['metering_households']]
    for table, kind, identity in (('household_accounts', 'account', 'account_id'), ('household_services', 'service', 'service_id')):
        identities.extend(TargetIdentity(kind, r[identity], r.get('household_id', '')) for r in rowsets[table])
    for plan in rowsets['household_plans']:
        meta = next((row for row in rowsets['utility_plan_metadata'] if row['plan_id'] == plan['plan_id']), None)
        components = []
        for component in rowsets['household_plan_components']:
            if component['plan_id'] == plan['plan_id']:
                rates = sorted((row['effective_from'], row['value']) for row in rowsets['household_plan_rates'] if row['plan_id'] == plan['plan_id'] and row['component_key'] == component['component_key'])
                components.append((component['component_key'], component['title'], component['charge_kind'], component['unit'], component['channel_role'], component['measurement_unit'], rates))
        roles = sorted((row['role_key'], row['title'], row['unit']) for row in rowsets['utility_plan_roles'] if row['plan_id'] == plan['plan_id'])
        payload = encode_json((plan['name'], plan['supplier_id'], None if meta is None else meta['provider_id'], None if meta is None else meta['catalog_service_id'], sorted(components), roles))
        identities.append(TargetIdentity('plan', plan['plan_id'], '', (payload,)))
    identities.extend(TargetIdentity('provider', r['supplier_id'], '', (r['name'],)) for r in rowsets['metering_suppliers'])
    identities.extend(TargetIdentity('supplier_account', r['supplier_account_id'], r['household_id'], (r['supplier_id'], r['account_number'])) for r in rowsets['metering_supplier_accounts'])
    identities.extend(TargetIdentity('catalog_service', r['catalog_service_id'], '', (r['title'], str(r['archived']))) for r in rowsets['utility_catalog_services'])
    identities.extend(TargetIdentity('provider_service', r['provider_id'], '', (r['catalog_service_id'], str(r['active']))) for r in rowsets['utility_provider_services'])
    identities.extend(TargetIdentity('meter_metadata', r['stream_id'], r['household_id'], (r['name'], r['origin'])) for r in rowsets['utility_meter_metadata'])
    identities.extend(TargetIdentity('meter_capability', r['stream_id'], '', (r['channel_id'], r['unit'])) for r in rowsets['utility_meter_capabilities'])
    account_keys = {r['account_key'] for r in rowsets['account_payments'] + rowsets['account_balance_adjustments']}
    endpoints = tuple(SavedEndpoint(str(r['channel_id']), r['period'], r['value'], (r['period'], str(r['channel_id']))) for r in rowsets['meter_readings'])
    components = {(r['service_key'], r['key']): r for r in rowsets['tariff_components']}
    lines = []
    for row in rowsets['charge_lines']:
        component = components.get((row['service_key'], row['component_key']))
        lines.append(SavedMeteredLine(None if component is None or component['channel_id'] is None else str(component['channel_id']), None if component is None else str(component['id']), row['service_key'], row['component_key'], None if component is None else component['charge_kind'], None if component is None else component['unit'], row['charge_kind'], row['unit'], row['period'], row['quantity'], row['interval_start'], row['interval_end'], (row['period'], row['service_key'], str(row['line_index']))))
    provenance_errors = []
    from adapters.metering_provenance import read_episode
    for row in rowsets['metering_charge_provenance']:
        try:
            read_episode(conn, row['period'], row['service_key'])
        except ValueError as error:
            provenance_errors.append(str(error))
    real = tuple(str(r['legacy_channel_id']) for r in conn.execute('SELECT DISTINCT l.legacy_channel_id FROM metering_legacy_channels l JOIN metering_episodes e USING(stream_id)'))
    normalized = dict(conn.execute('SELECT key,value FROM normalized_state'))
    versions = [r[0] for r in conn.execute('SELECT version FROM schema_migrations')]
    nonempty = {r["household_id"] for r in rowsets.get(DISPLACED_ACCOUNT_TABLE, ())} | {r['household_id'] for name in TARGET_FAMILIES if name not in ('household_workspace_state', 'household_plans', 'household_plan_components', 'household_plan_rates') for r in rowsets[name] if 'household_id' in r}
    nonempty.update(r["household_id"] for name in set(OPTIONAL_TARGET_FAMILIES) - set(REPORTING_CALENDAR_FAMILIES) for r in rowsets.get(name, ()))
    nonempty.update(_configuration_occupancy(rowsets))
    return SourceInventory(digest, tuple(tables), accepted_schema, max(versions, default=0), normalized.get('authoritative') == '1', schema_version(conn, 'metering_schema_versions'), schema_version(conn, 'household_schema_versions'), tuple(services), channels, tuple(sorted(account_keys)), tuple(snapshots), tuple(identities), (), tuple(sorted(nonempty)), tuple(provenance_errors), endpoints, tuple(lines), real,
                           tuple(r['household_id'] for r in rowsets.get(HOUSEHOLD_ARCHIVE_TABLE, ())), cutoffs)
