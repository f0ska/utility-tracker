"""Verify migrated identities and outputs against pre-write evidence."""
import json
from dataclasses import asdict, replace
from decimal import Decimal
from typing import cast

from adapters.household_ledger import HouseholdLedger
from adapters.household_migration.encoding import encode_json
from adapters.household_migration.rows import (
    encode_primary_key,
    quote_identifier,
    read_rows,
)
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from core.household_migration.encoding import canonical_value
from core.household_migration.families import SOURCE_FAMILIES, family_disposition
from core.household_migration.manifest import mapping_digest
from core.household_migration.records import (
    FamilyAccounting,
    MigrationError,
    MigrationResult,
)
from core.service_presets import BUILT_IN_PRESETS
from db_utility_configuration import catalogue_preset_role


class _ConnectionView:
    def __init__(self, conn):
        self.conn = conn

    def transaction(self, *, write=False):
        from contextlib import nullcontext
        return nullcontext(self.conn)


def _validate_tariff_edges(conn, manifest):
    """Verify every source-to-target edge and its mapped tariff content."""
    for service in manifest.services:
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        roles = {item.key: item.channel_key for item in preset.components}
        units = {item.key: item.unit for item in preset.channels}
        for source_id, target in service.component_map:
            source = conn.execute('SELECT * FROM tariff_components WHERE id=? AND service_key=? AND active=1', (source_id, service.source_service_key)).fetchone()
            component = conn.execute('SELECT charge_kind,unit,channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND component_key=?', (service.plan_id, target)).fetchone()
            role = roles[target]
            live_role = catalogue_preset_role(role) if role is not None and manifest.version == 3 else role
            if source is None or component is None or tuple(component) != (source['charge_kind'], source['unit'], live_role, units.get(cast(str, role))):
                raise MigrationError('Mapped tariff component differs: ' + source_id)
            expected = (service.plan_id, target)
            columns, _ = read_rows(conn, 'tariff_components')
            edge = conn.execute('SELECT target_id FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=? AND target_table=?', (manifest.migration_id, 'tariff_components', encode_primary_key(source, columns), 'household_plan_components')).fetchall()
            if len(edge) != 1 or json.loads(edge[0][0]) != list(expected):
                raise MigrationError('Mapped tariff component edge differs: ' + source_id)
            source_rates = conn.execute('SELECT * FROM tariff_rates WHERE component_id=? ORDER BY effective_from', (source_id,)).fetchall()
            target_rates = conn.execute('SELECT effective_from,value FROM household_plan_rates WHERE plan_id=? AND component_key=? ORDER BY effective_from', expected).fetchall()
            if [(r['effective_from'], None if r['value'] is None else Decimal(r['value'])) for r in source_rates] != [(r[0], None if r[1] is None else Decimal(r[1])) for r in target_rates]:
                raise MigrationError('Mapped tariff rate schedule differs: ' + source_id)
            columns, _ = read_rows(conn, 'tariff_rates')
            for rate in source_rates:
                edge = conn.execute('SELECT target_id FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=? AND target_table=?', (manifest.migration_id, 'tariff_rates', encode_primary_key(rate, columns), 'household_plan_rates')).fetchall()
                if len(edge) != 1 or json.loads(edge[0][0]) != [service.plan_id, target, rate['effective_from']]:
                    raise MigrationError('Mapped tariff rate edge differs: ' + source_id)


def reconcile(conn, manifest, source, details, ledger, proposed):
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
        expected.update(service_key=mapped.service_id, account_key=charge.account_id,
                        catalogue_reading_captions=False)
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
        columns, _ = read_rows(conn, table)
        for row in conn.execute(f'SELECT * FROM {table} WHERE {predicate}'):
            if table == 'charge_quantities' and str(row['component_id']) not in mapped_components:
                continue
            count = conn.execute('SELECT count(*) FROM household_migration_keys WHERE migration_id=? AND source_table=? AND source_pk=?', (manifest.migration_id, table, encode_primary_key(row, columns))).fetchone()[0]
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


def completed_result(conn, manifest):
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
        _, rows = read_rows(conn,table)
        archived = tuple(r[0] for r in conn.execute('SELECT payload FROM household_migration_source_rows WHERE migration_id=? AND source_table=? ORDER BY source_pk',(manifest.migration_id,table)))
        current = tuple(encode_json(canonical_value(tuple(r.values()))) for r in rows)
        if sorted(archived) != sorted(current):
            raise MigrationError('Frozen source archive differs: ' + table)
    for key in conn.execute('SELECT * FROM household_migration_keys WHERE migration_id=?',(manifest.migration_id,)):
        identity = json.loads(key['target_id'])
        table = key['target_table']
        pk,_ = read_rows(conn,table)
        values = identity if isinstance(identity,list) else [identity]
        if len(values) != len(pk) or not conn.execute(f'SELECT 1 FROM {quote_identifier(table)} WHERE ' + ' AND '.join(f'{quote_identifier(k)}=?' for k in pk), values).fetchone():
            raise MigrationError('Imported immutable identity missing: ' + table)
    return MigrationResult(result['migration_id'],result['source_digest'],result['mapping_digest'],tuple(FamilyAccounting(**r) for r in result['inventory']),result['identity_count'],result['completed'])
