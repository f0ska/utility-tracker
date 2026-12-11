"""Offline, atomic normalized-to-household transfer with an immutable archive."""
import json
import sqlite3
import tempfile
from collections import defaultdict
from dataclasses import asdict, replace
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

import db
import db_households
import db_metering
import db_utility_configuration
from adapters.household_ledger import HouseholdLedger
from adapters.household_migration_history import encode_imported_history
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.provider_availability import list_cutoffs
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_catalog_reader import load_utility_definition
from adapters.sqlite_households import SQLiteHouseholds, charge_write_scope
from adapters.sqlite_metering import SQLiteMetering
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
)
from core.household_migration import (
    HOUSEHOLD_ARCHIVE_TABLE,
    MIGRATION_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
    FamilyAccounting,
    MigrationError,
    MigrationManifest,
    MigrationPreview,
    MigrationResult,
    MigrationStreamSnapshot,
    SavedEndpoint,
    SavedMeteredLine,
    SchemaSignature,
    SourceChannel,
    SourceComponent,
    SourceInventory,
    SourceService,
    TableInventory,
    TargetIdentity,
    canonical_digest,
    canonical_value,
    family_disposition,
    historical_import,
    mapping_digest,
    serialize_manifest,
    validate_manifest,
)
from core.households import HouseholdPlan, preset_structure_signature
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.period_workflow import NamedValue, UtilityPeriodInput
from core.service_presets import BUILT_IN_PRESETS


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=lambda v: str(v) if isinstance(v, Decimal) else v.value)


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _schema(conn, name):
    columns = tuple((str(r[1]), str(r[2]), int(r[3]), r[4], int(r[5])) for r in conn.execute(f'PRAGMA table_info({_quote(name)})'))
    foreign = tuple(tuple(r)[2:] for r in conn.execute(f'PRAGMA foreign_key_list({_quote(name)})'))
    indexes = tuple(r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name", (name,)))
    guards = tuple(r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? ORDER BY name", (name,)))
    definition = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()[0]
    return SchemaSignature(columns, foreign, indexes, guards, definition)


@lru_cache(maxsize=1)
def _supported_schema():
    # Ask the authoritative schema owners, independently of the observed input.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'supported.sqlite3'
        db.init_db(path)
        with sqlite3.connect(path) as reference:
            db_metering.initialize(reference)
            db_households.initialize(reference)
            return tuple((name, _schema(reference, name)) for name in SOURCE_FAMILIES + TARGET_FAMILIES + MIGRATION_FAMILIES + UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES + (HOUSEHOLD_ARCHIVE_TABLE,))


@lru_cache(maxsize=1)
def _supported_upgraded_services_schema():
    # Historical ten-column owner definition, followed by the exact supported
    # append operations. Never derive this allowlist from the observed source.
    reference = sqlite3.connect(':memory:')
    try:
        reference.execute("""CREATE TABLE utility_services (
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
        )""")
        reference.execute("ALTER TABLE utility_services ADD COLUMN obligation_basis TEXT NOT NULL DEFAULT 'billed' CHECK (obligation_basis IN ('calculated', 'billed'))")
        reference.execute("ALTER TABLE utility_services ADD COLUMN reading_account_key TEXT NOT NULL DEFAULT ''")
        historical = _schema(reference, 'utility_services')
    finally:
        reference.close()
    fresh = dict(_supported_schema())['utility_services']
    return replace(fresh, columns=historical.columns, table_definition=historical.table_definition)


def _select_supported_schema(tables):
    upgraded = _supported_upgraded_services_schema()
    selected = any(table.name == 'utility_services' and table.schema == upgraded for table in tables)
    return tuple((name, upgraded if selected and name == 'utility_services' else schema)
                 for name, schema in _supported_schema())


def _rows(conn, name):
    pk = tuple(r[1] for r in sorted(conn.execute(f'PRAGMA table_info({_quote(name)})'), key=lambda r: r[5]) if r[5])
    # Rowid distinguishes supported compatibility tables without declared PKs.
    order = ','.join(map(_quote, pk)) if pk else 'rowid'
    return pk, tuple(dict(r) for r in conn.execute(f'SELECT * FROM {_quote(name)} ORDER BY {order}'))


def _pk(row, columns):
    return _json(canonical_value(tuple(row[c] for c in columns)))


def _table_payload(rows):
    return tuple(tuple(row.values()) for row in rows)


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
        pk, rows = _rows(conn, name)
        rowsets[name] = rows
        tables.append(TableInventory(name, pk, len(rows), canonical_digest(_table_payload(rows)), _schema(conn, name)))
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
    unknown = set(names) - expected - {HOUSEHOLD_ARCHIVE_TABLE}
    if expected - set(names) or unknown:
        raise MigrationError(f'Unsupported table population: missing={sorted(expected-set(names))}, unknown={sorted(unknown)}')
    if HOUSEHOLD_ARCHIVE_TABLE in rowsets:
        archive = next(t for t in tables if t.name == HOUSEHOLD_ARCHIVE_TABLE)
        if archive.schema != dict(_supported_schema())[HOUSEHOLD_ARCHIVE_TABLE]:
            raise MigrationError('Unsupported household archive schema')
    if _version(conn, 'utility_configuration_schema_versions') != 2:
        raise MigrationError('Unsupported utility configuration version')
    digest = canonical_digest(tuple((t.name, t.primary_key, _table_payload(rowsets[t.name])) for t in tables if t.name in SOURCE_FAMILIES))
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
        payload = _json((plan['name'], plan['supplier_id'], None if meta is None else meta['provider_id'], None if meta is None else meta['catalog_service_id'], sorted(components), roles))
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
    nonempty = {r['household_id'] for name in TARGET_FAMILIES if name not in ('household_workspace_state', 'household_plans', 'household_plan_components', 'household_plan_rates') for r in rowsets[name] if 'household_id' in r}
    nonempty.update(_configuration_occupancy(rowsets))
    return SourceInventory(digest, tuple(tables), _select_supported_schema(tables), max(versions, default=0), normalized.get('authoritative') == '1', _version(conn, 'metering_schema_versions'), _version(conn, 'household_schema_versions'), tuple(services), channels, tuple(sorted(account_keys)), tuple(snapshots), tuple(identities), (), tuple(sorted(nonempty)), tuple(provenance_errors), endpoints, tuple(lines), real,
                           tuple(r['household_id'] for r in rowsets.get(HOUSEHOLD_ARCHIVE_TABLE, ())), cutoffs)


def _version(conn, table):
    rows = tuple(r[0] for r in conn.execute(f'SELECT version FROM {table}'))
    return rows[0] if len(rows) == 1 else -1


def _source_details(conn):
    reader = NormalizedPeriodReader()
    accounts = dict(conn.execute('SELECT service_name,account_number FROM accounts'))
    result = {}
    for row in conn.execute('SELECT s.*, c.period,c.calculated,c.billed FROM charges c JOIN utility_services s ON s.key=c.service_key ORDER BY c.period,s.sort_order,s.key'):
        result[(row['period'], row['key'])] = (reader._details(conn, row['period'], row, accounts), reader._project(conn, row['period'], row, accounts))
    return result


def _oracle(conn, source, manifest):
    details = _source_details(conn)
    ledger = {a.source_account_key: asdict(SQLiteAccountLedger._read(conn, a.source_account_key)) for a in manifest.accounts}
    baselines = {s.stream_id: asdict(historical_import(manifest, s, source)) for s in manifest.streams if s.historical_episode}
    return _json({'details': [(list(key), asdict(detail), asdict(projected)) for key, (detail, projected) in details.items()], 'ledger': ledger, 'baselines': baselines, 'utility_configuration': [(t.name, t.primary_key, t.count, t.digest) for t in sorted(source.tables, key=lambda t: t.name) if t.name in UTILITY_CONFIGURATION_FAMILIES or t.name in PROVIDER_AVAILABILITY_FAMILIES]})


def preview(conn: sqlite3.Connection, manifest: MigrationManifest) -> MigrationPreview:
    """Read-only preparation; all checks bind to the complete source content."""
    source = inventory(conn)
    from datetime import date, timedelta
    prior = (date.fromisoformat(manifest.cutover_month + '-01') - timedelta(days=1)).strftime('%Y-%m')
    endpoints = {(e.channel_id, e.month): e.value for e in source.endpoints}
    candidates = []
    for stream in manifest.streams:
        if stream.channels and all((channel, prior) in endpoints for channel, _ in stream.channels):
            candidates.append((stream.stream_id, tuple(sorted((target, endpoints[(channel, prior)]) for channel, target in stream.channels))))
    source = replace(source, prior_month_candidates=tuple(candidates))
    diagnostics = validate_manifest(manifest, source)
    counts = {} if diagnostics else _proposed_target_counts(conn, manifest)
    accounting = tuple(FamilyAccounting(t.name, t.count, t.digest, family_disposition(t.name), target_count=counts.get(t.name, 0), retained_count=t.count) for t in source.tables if t.name in SOURCE_FAMILIES)
    existing = {(item.kind, item.identity) for item in source.target_identities}
    planned = []
    if manifest.version == 3:
        for kind, rows, attr in (('provider', manifest.providers, 'provider_id'), ('supplier_account', manifest.supplier_accounts, 'supplier_account_id'), ('catalog_service', manifest.catalog_services, 'catalog_service_id'), ('plan', manifest.tariffs, 'plan_id'), ('service', manifest.services, 'service_id')):
            planned.extend((kind, getattr(row, attr), 'reuse' if (kind, getattr(row, attr)) in existing else 'create') for row in rows)
        for row in manifest.provider_services:
            found = any(item.kind == 'provider_service' and item.identity == row.provider_id and item.text[0] == row.catalog_service_id for item in source.target_identities)
            planned.append(('provider_service', _json((row.provider_id, row.catalog_service_id)), 'reuse' if found else 'create'))
        planned.extend(('meter', row.stream_id, row.mode) for row in manifest.streams)
    return MigrationPreview(source.source_digest, mapping_digest(manifest), accounting, diagnostics, '' if diagnostics else _oracle(conn, source, manifest), tuple(planned))


def stable_id(migration_id, table, primary_key):
    return 'migration-' + canonical_digest((migration_id, table, primary_key))


class _ConnectionView:
    def __init__(self, conn):
        self.conn = conn

    def transaction(self, *, write=False):
        from contextlib import nullcontext
        return nullcontext(self.conn)


def _insert(conn, table, values):
    conn.execute(f'INSERT INTO {_quote(table)} ({",".join(map(_quote, values))}) VALUES ({",".join("?" for _ in values)})', tuple(values.values()))


def _record_key(conn, manifest, table, row, target, identity):
    columns, _ = _rows(conn, table)
    if not columns:
        raise MigrationError('Copied family lacks a stable key: ' + table)
    conn.execute('INSERT INTO household_migration_keys VALUES (?,?,?,?,?)', (manifest.migration_id, table, _pk(row, columns), target, _json(identity)))


def _archive(conn, manifest):
    for table in SOURCE_FAMILIES:
        columns, rows = _rows(conn, table)
        for index, row in enumerate(rows):
            pk = _pk(row, columns) if columns else _json(canonical_value((index,)))
            conn.execute('INSERT INTO household_migration_source_rows VALUES (?,?,?,?)', (manifest.migration_id, table, pk, _json(canonical_value(tuple(row.values())))))


def _configuration(conn, manifest, source):
    source_services = {r['key']: dict(r) for r in conn.execute('SELECT * FROM utility_services')}
    if manifest.version == 3:
        for provider in manifest.providers:
            conn.execute('INSERT INTO metering_suppliers(supplier_id,name) VALUES (?,?) ON CONFLICT(supplier_id) DO NOTHING', (provider.provider_id, provider.name))
        for service in manifest.catalog_services:
            conn.execute('INSERT INTO utility_catalog_services(catalog_service_id,title) VALUES (?,?) ON CONFLICT(catalog_service_id) DO NOTHING', (service.catalog_service_id, service.title))
        for membership in manifest.provider_services:
            conn.execute('INSERT INTO utility_provider_services(provider_id,catalog_service_id) VALUES (?,?) ON CONFLICT(provider_id,catalog_service_id) DO NOTHING', (membership.provider_id, membership.catalog_service_id))
    for household in manifest.households:
        if not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (household.household_id,)).fetchone():
            conn.execute('INSERT INTO metering_households VALUES (?,?,?)', (household.household_id, household.name, household.address))
        conn.execute('INSERT INTO household_migration_households VALUES (?,?,?)', (manifest.migration_id, household.household_id, manifest.cutover_month))
    if manifest.version == 3:
        for account in manifest.supplier_accounts:
            conn.execute('INSERT INTO metering_supplier_accounts(supplier_account_id,household_id,supplier_id,account_number) VALUES (?,?,?,?) ON CONFLICT(supplier_account_id) DO NOTHING', (account.supplier_account_id, account.household_id, account.provider_id, account.account_number))
    accounts = {a.source_account_key: a for a in manifest.accounts}
    for account in manifest.accounts:
        conn.execute('INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES (?,?,?,?)', (account.account_id, account.household_id, account.title, account.supplier_account_id))
    if manifest.version == 3:
        for tariff in manifest.tariffs:
            if not tariff.fixed_rates:
                continue
            if conn.execute('SELECT 1 FROM household_plans WHERE plan_id=?', (tariff.plan_id,)).fetchone():
                continue
            component = TariffComponentDefinition('recurring', tariff.name, ChargeKind.FIXED, rates=tuple(TariffRateDefinition(day, Decimal(amount)) for day, amount in tariff.fixed_rates))
            plan = HouseholdPlan(tariff.plan_id, tariff.name, 'service', (component,), tariff.provider_id)
            SQLiteHouseholds._insert_plan(conn, plan, {})
            conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin) VALUES (?,?,?,'explicit')", (tariff.plan_id, tariff.provider_id, tariff.catalog_service_id))
    for service in manifest.services:
        original = source_services[service.source_service_key]
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,catalog_service_id,title,sort_order) VALUES (?,?,?,?,?,?,?)', (service.service_id, service.household_id, preset.key, preset.version, service.catalog_service_id, service.title, original['sort_order']))
        definition = load_utility_definition(conn, service.source_service_key)
        if definition is None:
            raise MigrationError('Source service definition missing')
        component_map = dict(service.component_map)
        active = {str(r['id']): r['key'] for r in conn.execute('SELECT id,key FROM tariff_components WHERE service_key=? AND active=1', (service.source_service_key,))}
        key_map = {active[c]: target for c, target in component_map.items()}
        target_components = []
        from dataclasses import replace
        preset_components = {c.key: c for c in preset.components}
        for component in definition.components:
            target = key_map[component.key]
            target_components.append(replace(component, key=target, channel_key=preset_components[target].channel_key))
        tariff = next((t for t in manifest.tariffs if t.plan_id == service.plan_id), None)
        plan = HouseholdPlan(service.plan_id, tariff.name if tariff else service.title, preset_structure_signature(preset), tuple(target_components), service.provider_id)
        if not conn.execute('SELECT 1 FROM household_plans WHERE plan_id=?', (service.plan_id,)).fetchone():
            SQLiteHouseholds._insert_plan(conn, plan, {c.key: c.unit for c in preset.channels})
            if tariff is not None:
                conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin) VALUES (?,?,?,'explicit')", (tariff.plan_id, tariff.provider_id, tariff.catalog_service_id))
                conn.executemany('INSERT INTO utility_plan_roles(plan_id,role_key,title,unit) VALUES (?,?,?,?)', [(tariff.plan_id, c.key, c.title, c.unit) for c in preset.channels])
        # Historical FK ownership is technical; activity begins only at cutover.
        months = [r[0] for r in conn.execute('SELECT period FROM charges WHERE service_key=?', (service.source_service_key,))]
        assignment = min(months + [manifest.cutover_month])
        account = accounts[original['account_key']]
        historical_fixed = manifest.version == 3 and service.fixed_from_first_saved_month
        if manifest.version < 3 or (assignment != manifest.cutover_month and not historical_fixed):
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id) VALUES (?,?,?,?,?,?)', (service.household_id, service.service_id, assignment, account.account_id, service.submission_supplier_account_id, service.plan_id))
        if manifest.version == 3:
            fixed_months = (assignment, manifest.cutover_month) if historical_fixed and assignment != manifest.cutover_month else (manifest.cutover_month,)
            conn.executemany('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method) VALUES (?,?,?,?,?,?,?,?)', (
                (service.household_id, service.service_id, month, account.account_id, service.submission_supplier_account_id, service.cutover_plan_id, service.provider_id, service.cutover_method)
                for month in fixed_months
            ))
        elif assignment != manifest.cutover_month:
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id) VALUES (?,?,?,?,?,?)', (service.household_id, service.service_id, manifest.cutover_month, account.account_id, service.submission_supplier_account_id, service.plan_id))
        conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (service.household_id, service.service_id, manifest.cutover_month, int(service.cutover_active)))
        _record_key(conn, manifest, 'utility_services', original, 'household_services', service.service_id)
        for row in conn.execute('SELECT * FROM tariff_components WHERE service_key=? AND active=1 ORDER BY id', (service.source_service_key,)):
            target = component_map[str(row['id'])]
            _record_key(conn, manifest, 'tariff_components', row, 'household_plan_components', (service.plan_id, target))
            for rate in conn.execute('SELECT * FROM tariff_rates WHERE component_id=?', (row['id'],)):
                _record_key(conn, manifest, 'tariff_rates', rate, 'household_plan_rates', (service.plan_id, target, rate['effective_from']))
            default = conn.execute('SELECT * FROM quantity_defaults WHERE component_id=?', (row['id'],)).fetchone()
            if default is not None and row['charge_kind'] == 'quantity':
                conn.execute('INSERT INTO household_quantity_defaults VALUES (?,?,?,?)', (service.household_id, service.service_id, target, default['value']))
                _record_key(conn, manifest, 'quantity_defaults', default, 'household_quantity_defaults', (service.household_id, service.service_id, target))
    _streams(conn, manifest, source)
    stream_channels = {legacy: (s.stream_id, target) for s in manifest.streams for legacy, target in s.channels}
    for service in manifest.services:
        for source_component, target_component in service.component_map:
            row = conn.execute('SELECT charge_kind,channel_id FROM tariff_components WHERE id=?', (source_component,)).fetchone()
            if row['charge_kind'] == 'metered':
                stream, channel = stream_channels[str(row['channel_id'])]
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (service.household_id, service.service_id, target_component, stream, channel))
    if manifest.version == 3:
        db_utility_configuration.backfill(conn)
        for service in manifest.services:
            if service.cutover_method != 'metered':
                continue
            preset = BUILT_IN_PRESETS.get(service.preset_key)
            roles = {component.key: component.channel_key for component in preset.components}
            for source_component, target_component in service.component_map:
                row = conn.execute('SELECT charge_kind,channel_id FROM tariff_components WHERE id=?', (source_component,)).fetchone()
                if row['charge_kind'] == 'metered':
                    stream, channel = stream_channels[str(row['channel_id'])]
                    conn.execute('DELETE FROM utility_source_terms WHERE service_id=? AND component_key=? AND effective_month=?', (service.service_id, target_component, manifest.cutover_month))
                    conn.execute("INSERT INTO utility_measurement_bindings(household_id,service_id,component_key,effective_month,role_key,operation,origin) VALUES (?,?,?,?,?,'single','explicit') ON CONFLICT(service_id,component_key,effective_month) DO UPDATE SET role_key=excluded.role_key,operation='single',origin='explicit'", (service.household_id, service.service_id, target_component, manifest.cutover_month, roles[target_component]))
                    conn.execute('INSERT INTO utility_source_terms(service_id,component_key,effective_month,stream_id,channel_id) VALUES (?,?,?,?,?)', (service.service_id, target_component, manifest.cutover_month, stream, channel))
    return source_services


def _streams(conn, manifest, source):
    channels = {c.channel_id: c for c in source.channels}
    for stream in manifest.streams:
        if stream.mode == 'new':
            conn.execute('INSERT INTO metering_streams(stream_id,household_id) VALUES (?,?)', (stream.stream_id, stream.household_id))
            for index, (legacy, target) in enumerate(stream.channels):
                channel = channels[legacy]
                conn.execute('INSERT INTO metering_channels VALUES (?,?,?,?,?)', (stream.stream_id, target, channel.role, channel.unit, index))
            if stream.meter_present:
                imported = historical_import(manifest, stream, source) if stream.historical_episode else None
                opening_month = imported.opening_month if imported else manifest.cutover_month
                openings = imported.openings if imported else stream.opening_values
                episode_id = stable_id(manifest.migration_id, 'historical_episode', stream.stream_id)
                episode = MeterEpisode(episode_id, stream.stream_id, MeterBoundary(opening_month, 0), tuple(ChannelValue(k, Decimal(v)) for k, v in openings))
                grouped = defaultdict(list)
                if imported:
                    targets = dict(stream.channels)
                    for endpoint in imported.endpoints:
                        grouped[endpoint.month].append(ChannelValue(targets[endpoint.channel_id], Decimal(endpoint.value)))
                episode = replace(episode, readings=tuple(MonthlyReading(month, tuple(values)) for month, values in sorted(grouped.items())))
                physical = MeasurementStream(stream.stream_id, stream.household_id, tuple(MeasurementChannel(target, channels[legacy].role, channels[legacy].unit) for legacy, target in stream.channels))
                calculate_monthly_consumption(physical, (episode,), manifest.cutover_month)
                conn.execute('INSERT INTO metering_episodes VALUES (?,?,?,?,NULL,NULL)', (episode_id, stream.stream_id, opening_month, 0))
                SQLiteMetering._write_values(conn, episode, 'opening', opening_month, episode.opening_values)
                for reading in episode.readings:
                    conn.execute('INSERT INTO metering_reading_months VALUES (?,?)', (episode_id, reading.month))
                    SQLiteMetering._write_values(conn, episode, 'monthly', reading.month, reading.values)
        conn.execute('INSERT INTO household_migration_streams VALUES (?,?,?,?)', (manifest.migration_id, stream.stream_id, stream.household_id, manifest.cutover_month))
        if manifest.version == 3:
            conn.execute("INSERT INTO utility_meter_metadata(stream_id,household_id,service_type_id,name,origin) VALUES (?,?,NULL,?,'explicit') ON CONFLICT(stream_id) DO NOTHING", (stream.stream_id, stream.household_id, stream.display_name))
            conn.execute("UPDATE utility_meter_metadata SET name=?,service_type_id=NULL,origin='explicit' WHERE stream_id=? AND origin='legacy' AND name=''", (stream.display_name, stream.stream_id))
            for _, target in stream.channels:
                unit = conn.execute('SELECT unit FROM metering_channels WHERE stream_id=? AND channel_id=?', (stream.stream_id, target)).fetchone()[0]
                conn.execute('INSERT INTO utility_meter_capabilities(stream_id,channel_id,unit) VALUES (?,?,?) ON CONFLICT(stream_id,channel_id) DO NOTHING', (stream.stream_id, target, unit))


def _period_population(conn, manifest):
    """Read-only ownership population, including ledger-only and empty months."""
    services = {s.source_service_key: s for s in manifest.services}
    accounts = {a.source_account_key: a for a in manifest.accounts}
    populations = defaultdict(set)
    for row in conn.execute('SELECT period,service_key FROM charges UNION SELECT r.period,c.service_key FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id UNION SELECT q.period,c.service_key FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id'):
        populations[row['period']].add(services[row['service_key']].household_id)
    for table in ('account_payments', 'account_balance_adjustments'):
        for row in conn.execute(f'SELECT period,account_key FROM {table}'):
            populations[row['period']].add(accounts[row['account_key']].household_id)
    return {row['period']: tuple(sorted(populations[row['period']] or {manifest.empty_period_household_id})) for row in conn.execute('SELECT period FROM periods ORDER BY period')}


def _proposed_target_counts(conn, manifest):
    counts = dict.fromkeys(SOURCE_FAMILIES, 0)
    for table in ('utility_services', 'charges', 'charge_lines', 'account_payments',
                  'account_balance_adjustments', 'account_payment_reversals',
                  'account_balance_adjustment_reversals', 'charge_skips', 'charge_skip_reversals'):
        counts[table] = conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
    counts['periods'] = sum(len(households) for households in _period_population(conn, manifest).values())
    counts['tariff_components'] = conn.execute('SELECT count(*) FROM tariff_components WHERE active=1').fetchone()[0]
    counts['tariff_rates'] = conn.execute('SELECT count(*) FROM tariff_rates r JOIN tariff_components c ON c.id=r.component_id WHERE c.active=1').fetchone()[0]
    counts['quantity_defaults'] = conn.execute("SELECT count(*) FROM quantity_defaults d JOIN tariff_components c ON c.id=d.component_id WHERE c.active=1 AND c.charge_kind='quantity'").fetchone()[0]
    mapped_components = {component for service in manifest.services for component, _ in service.component_map}
    counts['charge_quantities'] = sum(str(row[0]) in mapped_components for row in conn.execute('SELECT q.component_id FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id JOIN charges ch ON ch.service_key=c.service_key AND ch.period=q.period'))
    return counts


def _periods(conn, manifest):
    populations = _period_population(conn, manifest)
    for row in conn.execute('SELECT * FROM periods ORDER BY period'):
        for household in populations[row['period']]:
            conn.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', (household, row['period']))
            _record_key(conn, manifest, 'periods', row, 'household_periods', (household, row['period']))


def _charges(conn, manifest, originals, details, inject):
    accounts = {a.source_account_key: a for a in manifest.accounts}
    mappings = {s.source_service_key: s for s in manifest.services}
    for index, row in enumerate(conn.execute('SELECT * FROM charges ORDER BY period,service_key').fetchall()):
        service = mappings[row['service_key']]
        original = originals[row['service_key']]
        detail, projected = details[(row['period'], row['service_key'])]
        account = accounts[original['account_key']]
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        identity = (service.household_id, row['period'], service.service_id)
        assignment = conn.execute('SELECT min(effective_month) FROM household_assignments WHERE household_id=? AND service_id=?', (service.household_id, service.service_id)).fetchone()[0]
        component_map = dict(service.component_map)
        source_components = {str(r['id']): dict(r) for r in conn.execute('SELECT * FROM tariff_components WHERE service_key=?', (row['service_key'],))}
        key_map = {source_components[k]['key']: target for k, target in component_map.items()}
        source_definition = load_utility_definition(conn, row['service_key'])
        if source_definition is None:
            raise MigrationError('Source service definition missing')
        kinds = {component.kind.value for component in source_definition.components}
        billing_method = ('monthly_amount' if original['billing_mode'] == 'billed_only' else
                          'legacy_quantity' if 'quantity' in kinds else
                          'metered' if 'metered' in kinds else
                          'fixed' if kinds else 'monthly_amount')
        roles = {c.key: c for c in preset.channels}
        source_channels = {str(r['id']): r['key'] for r in conn.execute('SELECT id,key FROM meter_channels WHERE service_key=?', (row['service_key'],))}
        channel_map = {}
        for source_id, target in service.component_map:
            component = source_components[source_id]
            if component['channel_id'] is not None:
                target_role = next(c.channel_key for c in preset.components if c.key == target)
                channel_map[source_channels[str(component['channel_id'])]] = target_role
        definition = replace(source_definition, key=service.service_id, channels=tuple(MeterChannelDefinition(c.key,c.title,c.unit,c.show_unit) for c in roles.values()), components=tuple(replace(c,key=key_map[c.key],channel_key=channel_map.get(c.channel_key)) for c in source_definition.components))
        # Correction uses the immediate prior month, as the original writer does.
        from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
        previous = SQLiteNormalizedPeriodWorkflow._previous_readings(conn, row['period'], {key: identity for identity, key in source_channels.items()})
        current = tuple(NamedValue(channel_map[r['key']], Decimal(r['value'])) for r in conn.execute('SELECT c.key,r.value FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id WHERE r.period=? AND c.service_key=? AND c.active=1', (row['period'], row['service_key'])) if r['key'] in channel_map)
        previous = tuple(NamedValue(channel_map[key], value) for key, value in previous.items() if key in channel_map)
        quantities = tuple(NamedValue(component_map[str(r['component_id'])], Decimal(r['value'])) for r in conn.execute('SELECT q.* FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id WHERE q.period=? AND c.service_key=? AND c.active=1', (row['period'], row['service_key'])) if str(r['component_id']) in component_map)
        episode = detail.episode_provenance
        metered = None if episode is None else tuple(NamedValue(key_map[v.key], v.value) for v in episode.metered_quantities)
        earlier = conn.execute('SELECT 1 FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id WHERE c.service_key=? AND r.period<? LIMIT 1', (row['service_key'], row['period'])).fetchone() is not None
        eligible = earlier or episode is not None
        raw_provenance = conn.execute('SELECT * FROM metering_charge_provenance WHERE period=? AND service_key=?', (row['period'], row['service_key'])).fetchone()
        raw_source = {'charge': dict(row), 'service': original, 'provenance': None if raw_provenance is None else dict(raw_provenance), 'manifest': serialize_manifest(manifest), 'projection': asdict(projected), 'source_order': [k for k in details if k[0] == row['period']].index((row['period'], row['service_key']))}
        payload = encode_imported_history(detail, definition, UtilityPeriodInput(service.service_id, readings=current, quantities=quantities), previous_readings=previous, metered_quantities=metered, raw_source=raw_source, calculated_eligible=eligible)
        with charge_write_scope(conn, 'period_save', (identity,)):
            conn.execute('''INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,provider_id,catalog_service_id,billing_method,assignment_month,preset_key,preset_version,title,payment_account_text,submission_account_text,payment_supplier_account_id,submission_supplier_account_id,calculated,billed,obligation_basis)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (*identity, account.account_id, service.plan_id, service.provider_id, service.catalog_service_id, billing_method, assignment, preset.key, preset.version, detail.title, detail.account_number, detail.reading_account_number, account.supplier_account_id, service.submission_supplier_account_id, row['calculated'], row['billed'], original['obligation_basis']))
            for line in conn.execute('SELECT * FROM charge_lines WHERE period=? AND service_key=? ORDER BY line_index', (row['period'],row['service_key'])).fetchall():
                target_key = key_map.get(line['component_key'], line['component_key'])
                conn.execute('INSERT INTO household_charge_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (*identity, line['line_index'], target_key, line['title'], line['charge_kind'], line['unit'], line['quantity'], line['rate'], line['amount'], line['interval_start'], line['interval_end']))
                _record_key(conn, manifest, 'charge_lines', line, 'household_charge_lines', (*identity,line['line_index']))
            for quantity in conn.execute('SELECT q.* FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id WHERE q.period=? AND c.service_key=?', (row['period'],row['service_key'])).fetchall():
                if str(quantity['component_id']) in component_map:
                    target_key = component_map[str(quantity['component_id'])]
                    conn.execute('INSERT INTO household_charge_inputs VALUES (?,?,?,?,?)', (*identity,target_key,quantity['value']))
                    _record_key(conn, manifest, 'charge_quantities', quantity, 'household_charge_inputs', (*identity,target_key))
            conn.execute('INSERT INTO household_charge_provenance VALUES (?,?,?,?,?)', (*identity,1,payload))
        conn.execute('INSERT INTO household_migration_charge_facts VALUES (?,?,?,?,?)', (manifest.migration_id,*identity,int(eligible)))
        _record_key(conn, manifest, 'charges', row, 'household_charges', identity)
        if index == 0:
            inject('after_first_charge')


def _ledger(conn, manifest, inject):
    accounts = {a.source_account_key: a for a in manifest.accounts}
    services = {s.source_service_key: s for s in manifest.services}
    for table, target in (('account_payments','household_payments'), ('account_balance_adjustments','household_adjustments')):
        for row in conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall():
            account = accounts[row['account_key']]
            identity = stable_id(manifest.migration_id, table, row['id'])
            values: dict[str, Any] = dict(fact_id=identity,household_id=account.household_id,account_id=account.account_id,effective_month=row['period'],amount=row['amount'])
            if table == 'account_payments':
                source_service = row['source_service_key']
                source_month = (row['source_period'] or row['period']) if source_service else None
                values.update(paid_date=row['paid_date'],source_month=source_month,source_service_id=None if source_service is None else services[source_service].service_id)
            else:
                values.update(reason=row['reason'],created_at=row['created_at'])
            _insert(conn,target,values)
            _record_key(conn,manifest,table,row,target,identity)
            inject('midway_ledger')
    for row in conn.execute('SELECT * FROM charge_skips ORDER BY id').fetchall():
        service = services[row['service_key']]
        identity = stable_id(manifest.migration_id,'charge_skips',row['id'])
        _insert(conn,'household_skips',dict(fact_id=identity,household_id=service.household_id,month=row['period'],service_id=service.service_id))
        _record_key(conn,manifest,'charge_skips',row,'household_skips',identity)
    for table,target,parent,key in (('account_payment_reversals','household_payment_reversals','account_payments','payment_id'), ('account_balance_adjustment_reversals','household_adjustment_reversals','account_balance_adjustments','adjustment_id'), ('charge_skip_reversals','household_skip_reversals','charge_skips','skip_id')):
        for row in conn.execute(f'SELECT * FROM {table}').fetchall():
            original = conn.execute(f'SELECT * FROM {parent} WHERE id=?', (row[key],)).fetchone()
            if parent == 'charge_skips':
                household = services[original['service_key']].household_id
            else:
                household = accounts[original['account_key']].household_id
            identity = stable_id(manifest.migration_id,parent,row[key])
            values = dict(fact_id=identity,household_id=household,reason=row['reason'],created_at=row['created_at'])
            if parent != 'charge_skips':
                values['account_id'] = accounts[original['account_key']].account_id
            _insert(conn,target,values)
            _record_key(conn,manifest,table,row,target,identity)


def _validate_tariff_edges(conn, manifest):
    """Verify every source-to-target edge and its mapped tariff content."""
    for service in manifest.services:
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        roles = {item.key: item.channel_key for item in preset.components}
        units = {item.key: item.unit for item in preset.channels}
        for source_id, target in service.component_map:
            source = conn.execute('SELECT * FROM tariff_components WHERE id=? AND service_key=? AND active=1', (source_id, service.source_service_key)).fetchone()
            component = conn.execute('SELECT charge_kind,unit,channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND component_key=?', (service.plan_id, target)).fetchone()
            if source is None or component is None or tuple(component) != (source['charge_kind'], source['unit'], roles[target], units.get(cast(str, roles[target]))):
                raise MigrationError('Mapped tariff component differs: ' + source_id)
            expected = (service.plan_id, target)
            columns, _ = _rows(conn, 'tariff_components')
            edge = conn.execute('SELECT target_id FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=? AND target_table=?', (manifest.migration_id, 'tariff_components', _pk(source, columns), 'household_plan_components')).fetchall()
            if len(edge) != 1 or json.loads(edge[0][0]) != list(expected):
                raise MigrationError('Mapped tariff component edge differs: ' + source_id)
            source_rates = conn.execute('SELECT * FROM tariff_rates WHERE component_id=? ORDER BY effective_from', (source_id,)).fetchall()
            target_rates = conn.execute('SELECT effective_from,value FROM household_plan_rates WHERE plan_id=? AND component_key=? ORDER BY effective_from', expected).fetchall()
            if [(r['effective_from'], None if r['value'] is None else Decimal(r['value'])) for r in source_rates] != [(r[0], None if r[1] is None else Decimal(r[1])) for r in target_rates]:
                raise MigrationError('Mapped tariff rate schedule differs: ' + source_id)
            columns, _ = _rows(conn, 'tariff_rates')
            for rate in source_rates:
                edge = conn.execute('SELECT target_id FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=? AND target_table=?', (manifest.migration_id, 'tariff_rates', _pk(rate, columns), 'household_plan_rates')).fetchall()
                if len(edge) != 1 or json.loads(edge[0][0]) != [service.plan_id, target, rate['effective_from']]:
                    raise MigrationError('Mapped tariff rate edge differs: ' + source_id)


def _reconcile(conn, manifest, source, details, ledger, proposed):
    _validate_tariff_edges(conn, manifest)
    view = _ConnectionView(conn)
    for account in manifest.accounts:
        if HouseholdLedger(view, account.household_id)._read(conn, account.account_id) != ledger[account.source_account_key]:
            raise MigrationError('Full account settlement mismatch: ' + account.source_account_key)
    mappings = {s.source_service_key:s for s in manifest.services}
    for key,(original, projected) in details.items():
        month, source_key = key
        mapped = mappings[source_key]
        charge = next(c for c in HouseholdPeriods._read(conn,mapped.household_id,month).charges if c.service_id == mapped.service_id)
        target = HouseholdPeriodReader._details(charge)
        # Compare every public field after explicit identity translation.
        from application.household_storage import QuickReportContext
        expected_context = QuickReportContext(original.service_key, getattr(original, 'preset_key', ''), original.account_key, getattr(original, 'submission_account_explicit', False))
        if target.quick_report_context != expected_context:
            raise MigrationError('Historical quick-report context mismatch: ' + str(key))
        expected = asdict(original)
        actual = asdict(target)
        for extra in ('preset_key','household_id','plan_id','submission_account_explicit','quick_report_context'):
            actual.pop(extra,None)
        expected.update(service_key=mapped.service_id,account_key=charge.account_id)
        component_keys = {r['key']:dict(mapped.component_map).get(str(r['id']), r['key']) for r in conn.execute('SELECT id,key FROM tariff_components WHERE service_key=?', (source_key,))}
        for line in expected['lines']:
            line['component_key'] = component_keys.get(line['component_key'],line['component_key'])
        if actual != expected:
            raise MigrationError('Historical public detail mismatch: ' + str(key))
        from adapters.household_migration_history import imported_projection
        target_projection = imported_projection(charge)
        projected_expected = replace(projected,key=mapped.service_id,account_key=charge.account_id)
        if target_projection != projected_expected:
            raise MigrationError('Historical public utility projection mismatch: ' + str(key))
    if conn.execute('PRAGMA foreign_key_check').fetchone():
        raise MigrationError('Foreign key reconciliation failed')
    for table in ('household_write_scope','metering_write_scope'):
        if conn.execute(f'SELECT 1 FROM {table}').fetchone():
            raise MigrationError('Leaked write scope: ' + table)
    if {r[0] for r in conn.execute('SELECT household_id FROM household_migration_households WHERE migration_id=?',(manifest.migration_id,))} != {h.household_id for h in manifest.households}:
        raise MigrationError('Incomplete household ownership coverage')
    # Every mandatory copied fact has exactly one identity; periods may fan out.
    mandatory = {
        'utility_services': '1',
        'tariff_components': 'active=1',
        'tariff_rates': 'component_id IN (SELECT id FROM tariff_components WHERE active=1)',
        'quantity_defaults': "component_id IN (SELECT id FROM tariff_components WHERE active=1 AND charge_kind='quantity')",
        'periods': '1', 'charges': '1', 'charge_lines': '1',
        'charge_quantities': 'EXISTS(SELECT 1 FROM tariff_components c JOIN charges ch ON ch.service_key=c.service_key WHERE c.id=charge_quantities.component_id AND ch.period=charge_quantities.period)',
        'account_payments': '1', 'account_balance_adjustments': '1',
        'account_payment_reversals': '1', 'account_balance_adjustment_reversals': '1',
        'charge_skips': '1', 'charge_skip_reversals': '1',
    }
    mapped_components = {component for service in manifest.services for component, _ in service.component_map}
    for table, predicate in mandatory.items():
        columns, _ = _rows(conn, table)
        for row in conn.execute(f'SELECT * FROM {table} WHERE {predicate}'):
            if table == 'charge_quantities' and str(row['component_id']) not in mapped_components:
                continue
            count = conn.execute('SELECT count(*) FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=?', (manifest.migration_id, table, _pk(row, columns))).fetchone()[0]
            if (count < 1 if table == 'periods' else count != 1):
                raise MigrationError('Incomplete/excess target identity coverage: ' + table)
    # Archive accounting is exhaustive, including retained-only facts.
    accounting = []
    predicted = {item.family: item.target_count for item in proposed}
    for table in source.tables:
        if table.name not in SOURCE_FAMILIES:
            continue
        archived = conn.execute('SELECT count(*) FROM household_migration_source_rows WHERE migration_id=? AND source_table=?',(manifest.migration_id,table.name)).fetchone()[0]
        if archived != table.count:
            raise MigrationError('Source archive coverage mismatch: ' + table.name)
        copied = conn.execute('SELECT count(*) FROM household_migration_keys WHERE migration_id=? AND source_table=?',(manifest.migration_id,table.name)).fetchone()[0]
        if copied != predicted[table.name]:
            raise MigrationError('Target identity count mismatch: ' + table.name)
        accounting.append(FamilyAccounting(table.name,table.count,table.digest,family_disposition(table.name),copied,archived,0))
    return tuple(accounting)


def _completed(conn, manifest):
    row = conn.execute('SELECT * FROM household_migration_runs WHERE migration_id=?', (manifest.migration_id,)).fetchone()
    if row is None:
        if conn.execute('SELECT 1 FROM household_migration_runs').fetchone():
            raise MigrationError('Normalized source namespace already imported')
        return None
    if not row['completed'] or row['source_digest'] != manifest.source_digest or row['mapping_digest'] != mapping_digest(manifest):
        raise MigrationError('Migration identity/source/mapping differs or run incomplete')
    result = json.loads(row['reconciliation'])
    # Shared metering facts may legitimately advance; frozen normalized sources may not.
    from db_household_migration import FROZEN_SOURCE_TABLES
    for table in FROZEN_SOURCE_TABLES:
        _, rows = _rows(conn,table)
        archived = tuple(r[0] for r in conn.execute('SELECT payload FROM household_migration_source_rows WHERE migration_id=? AND source_table=? ORDER BY source_pk',(manifest.migration_id,table)))
        current = tuple(_json(canonical_value(tuple(r.values()))) for r in rows)
        if sorted(archived) != sorted(current):
            raise MigrationError('Frozen source archive differs: ' + table)
    for key in conn.execute('SELECT * FROM household_migration_keys WHERE migration_id=?',(manifest.migration_id,)):
        identity = json.loads(key['target_id'])
        table = key['target_table']
        pk,_ = _rows(conn,table)
        values = identity if isinstance(identity,list) else [identity]
        if len(values) != len(pk) or not conn.execute(f'SELECT 1 FROM {_quote(table)} WHERE ' + ' AND '.join(f'{_quote(k)}=?' for k in pk), values).fetchone():
            raise MigrationError('Imported immutable identity missing: ' + table)
    return MigrationResult(result['migration_id'],result['source_digest'],result['mapping_digest'],tuple(FamilyAccounting(**r) for r in result['inventory']),result['identity_count'],result['completed'])


def apply(conn: sqlite3.Connection, manifest: MigrationManifest, expected_preview: MigrationPreview, *, failure_injector=None) -> MigrationResult:
    """Own exactly one SQLite transaction, including archive/facts/reconciliation."""
    if conn.in_transaction:
        raise MigrationError('Apply requires no pending transaction')
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    inject = failure_injector or (lambda phase: None)
    try:
        conn.execute('BEGIN IMMEDIATE')
        completed = _completed(conn,manifest)
        if completed is not None:
            conn.commit()
            return completed
        fresh = preview(conn,manifest)
        if fresh != expected_preview or fresh.diagnostics:
            raise MigrationError('Stale or invalid migration preview: ' + str(fresh.diagnostics))
        source = inventory(conn)
        details = _source_details(conn)
        ledger = {a.source_account_key:SQLiteAccountLedger._read(conn,a.source_account_key) for a in manifest.accounts}
        # Reconciliation holds the exact canonical manifest, independent of runtime state.
        conn.execute('INSERT INTO household_migration_runs VALUES (?,?,?,?,?,?,0)',(manifest.migration_id,source.source_digest,mapping_digest(manifest),manifest.cutover_month,manifest.version,serialize_manifest(manifest)))
        _archive(conn,manifest)
        originals = _configuration(conn,manifest,source)
        db_utility_configuration.backfill(conn)
        inject('after_utility_configuration')
        inject('after_endpoints')
        _periods(conn,manifest)
        _charges(conn,manifest,originals,details,inject)
        _ledger(conn,manifest,inject)
        inject('during_reconciliation')
        accounting = _reconcile(conn,manifest,source,details,ledger,fresh.inventory)
        count = conn.execute('SELECT count(*) FROM household_migration_keys WHERE migration_id=?',(manifest.migration_id,)).fetchone()[0]
        result = MigrationResult(manifest.migration_id,source.source_digest,mapping_digest(manifest),accounting,count,True)
        conn.execute("INSERT INTO household_workspace_state VALUES (1,'household',?) ON CONFLICT(singleton) DO UPDATE SET workspace_kind=excluded.workspace_kind,household_id=excluded.household_id",(manifest.selected_household_id,))
        inject('before_completion')
        conn.execute('UPDATE household_migration_runs SET reconciliation=?,completed=1 WHERE migration_id=?',(_json({'manifest':json.loads(serialize_manifest(manifest)),**asdict(result)}),manifest.migration_id))
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
