"""Execute an offline household migration in one SQLite transaction."""
import json
import sqlite3
from dataclasses import asdict

import db_utility_configuration
from adapters.household_migration.encoding import encode_json
from adapters.household_migration.preparation import preview
from adapters.household_migration.reconciliation import completed_result, reconcile
from adapters.household_migration.source_inventory import inventory
from adapters.household_migration.source_periods import source_details
from adapters.household_migration.transfer import (
    archive_source,
    transfer_charges,
    transfer_configuration,
    transfer_ledger,
    transfer_periods,
)
from adapters.sqlite_account_ledger import read_source_account_ledger
from core.household_migration.manifest import mapping_digest, serialize_manifest
from core.household_migration.records import (
    MigrationError,
    MigrationManifest,
    MigrationPreview,
    MigrationResult,
)


def apply(conn: sqlite3.Connection, manifest: MigrationManifest, expected_preview: MigrationPreview, *, failure_injector=None) -> MigrationResult:
    """Own exactly one SQLite transaction, including archive/facts/reconciliation."""
    if conn.in_transaction:
        raise MigrationError('Apply requires no pending transaction')
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    inject = failure_injector or (lambda phase: None)
    try:
        conn.execute('BEGIN IMMEDIATE')
        completed = completed_result(conn,manifest)
        if completed is not None:
            conn.commit()
            return completed
        fresh = preview(conn,manifest)
        if fresh != expected_preview or fresh.diagnostics:
            raise MigrationError('Stale or invalid migration preview: ' + str(fresh.diagnostics))
        source = inventory(conn)
        details = source_details(conn)
        ledger = {a.source_account_key:read_source_account_ledger(conn,a.source_account_key) for a in manifest.accounts}
        # Reconciliation holds the exact canonical manifest, independent of runtime state.
        conn.execute('INSERT INTO household_migration_runs VALUES (?,?,?,?,?,?,0)',(manifest.migration_id,source.source_digest,mapping_digest(manifest),manifest.cutover_month,manifest.version,serialize_manifest(manifest)))
        archive_source(conn,manifest)
        originals = transfer_configuration(conn,manifest,source)
        db_utility_configuration.backfill(conn)
        inject('after_utility_configuration')
        inject('after_endpoints')
        transfer_periods(conn,manifest)
        transfer_charges(conn,manifest,originals,details,inject)
        transfer_ledger(conn,manifest,inject)
        inject('during_reconciliation')
        accounting = reconcile(conn,manifest,source,details,ledger,fresh.inventory)
        count = conn.execute('SELECT count(*) FROM household_migration_keys WHERE migration_id=?',(manifest.migration_id,)).fetchone()[0]
        result = MigrationResult(manifest.migration_id,source.source_digest,mapping_digest(manifest),accounting,count,True)
        conn.execute("INSERT INTO household_workspace_state VALUES (1,'household',?) ON CONFLICT(singleton) DO UPDATE SET workspace_kind=excluded.workspace_kind,household_id=excluded.household_id",(manifest.selected_household_id,))
        inject('before_completion')
        conn.execute('UPDATE household_migration_runs SET reconciliation=?,completed=1 WHERE migration_id=?',(encode_json({'manifest':json.loads(serialize_manifest(manifest)),**asdict(result)}),manifest.migration_id))
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
