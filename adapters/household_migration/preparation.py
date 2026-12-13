"""Prepare a read-only SQLite migration preview."""
import sqlite3
from dataclasses import asdict, replace

from adapters.household_migration.encoding import encode_json
from adapters.household_migration.source_inventory import inventory
from adapters.household_migration.source_periods import (
    period_population,
    source_details,
)
from adapters.sqlite_account_ledger import read_source_account_ledger
from core.household_migration.families import (
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
    family_disposition,
)
from core.household_migration.historical_measurements import historical_import
from core.household_migration.manifest import mapping_digest
from core.household_migration.records import (
    FamilyAccounting,
    MigrationManifest,
    MigrationPreview,
)
from core.household_migration.validation import validate_manifest


def _oracle(conn, source, manifest):
    details = source_details(conn)
    ledger = {a.source_account_key: asdict(read_source_account_ledger(conn, a.source_account_key)) for a in manifest.accounts}
    baselines = {s.stream_id: asdict(historical_import(manifest, s, source)) for s in manifest.streams if s.historical_episode}
    return encode_json({'details': [(list(key), asdict(detail), asdict(projected)) for key, (detail, projected) in details.items()], 'ledger': ledger, 'baselines': baselines, 'utility_configuration': [(t.name, t.primary_key, t.count, t.digest) for t in sorted(source.tables, key=lambda t: t.name) if t.name in UTILITY_CONFIGURATION_FAMILIES or t.name in PROVIDER_AVAILABILITY_FAMILIES]})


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
            planned.append(('provider_service', encode_json((row.provider_id, row.catalog_service_id)), 'reuse' if found else 'create'))
        planned.extend(('meter', row.stream_id, row.mode) for row in manifest.streams)
    return MigrationPreview(source.source_digest, mapping_digest(manifest), accounting, diagnostics, '' if diagnostics else _oracle(conn, source, manifest), tuple(planned))


def _proposed_target_counts(conn, manifest):
    counts = dict.fromkeys(SOURCE_FAMILIES, 0)
    for table in ('utility_services', 'charges', 'charge_lines', 'account_payments',
                  'account_balance_adjustments', 'account_payment_reversals',
                  'account_balance_adjustment_reversals', 'charge_skips', 'charge_skip_reversals'):
        counts[table] = conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
    counts['periods'] = sum(len(households) for households in period_population(conn, manifest).values())
    counts['tariff_components'] = conn.execute('SELECT count(*) FROM tariff_components WHERE active=1').fetchone()[0]
    counts['tariff_rates'] = conn.execute('SELECT count(*) FROM tariff_rates r JOIN tariff_components c ON c.id=r.component_id WHERE c.active=1').fetchone()[0]
    counts['quantity_defaults'] = conn.execute("SELECT count(*) FROM quantity_defaults d JOIN tariff_components c ON c.id=d.component_id WHERE c.active=1 AND c.charge_kind='quantity'").fetchone()[0]
    mapped_components = {component for service in manifest.services for component, _ in service.component_map}
    counts['charge_quantities'] = sum(str(row[0]) in mapped_components for row in conn.execute('SELECT q.component_id FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id JOIN charges ch ON ch.service_key=c.service_key AND ch.period=q.period'))
    return counts
