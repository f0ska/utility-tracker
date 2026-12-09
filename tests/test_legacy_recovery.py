"""Recovery preserves the archived legacy workspace as a usable database."""
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import db
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_migration import apply, preview
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_metering import SQLiteMetering
from core.accounts import AccountUpdate
from core.defaults import QuantityDefaultUpdate
from core.metering import ChannelValue
from core.period_workflow import BilledUpdate, UtilityPeriodInput
from core.tariff_workflow import RateUpdate
from core.utility_configuration import ProviderCutoff
from tests.test_household_migration import MigrationFixture


class LegacyRecoveryTests(MigrationFixture):
    def test_recovered_workspace_accepts_legacy_period(self):
        self.conn.execute("UPDATE metering_activations SET first_month='2027-01'")
        self.conn.commit()
        self.raw = self.mapping()
        from tests.test_household_migration_schema_compatibility import (
            digest,
            source_state,
        )

        baseline_families = source_state(self.conn)[1]
        baseline_digests = {name: (len(rows), digest(rows)) for name, (_, rows) in baseline_families.items()}
        baseline_details = NormalizedPeriodReader(self.factory).get_utility_details('2026-06', 'gas')
        baseline_ledger = SQLiteAccountLedger(self.factory).get('gas')
        baseline_streams = SQLiteMetering(self.factory).list_streams(self.household)
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        household_ledger = HouseholdLedger(self.store, self.household)
        household_ledger.append_account_payment('account-gas', '2026-09', Decimal('7'), '2026-09-10')
        household_after = household_ledger.get('account-gas')
        transitions = HouseholdMetering(self.store, lambda: date(2026, 9, 15))
        removal = transitions.prepare(self.household, 'real-gas', 'remove')
        transitions.commit(removal, (ChannelValue('main', Decimal('8')),))
        self.store.archive_household('empty')
        provider = self.store.list_suppliers()[0].supplier_id
        cutoff = ProviderCutoff(provider, None, '2026-10')
        self.store.commit_provider_cutoff(self.store.prepare_provider_cutoff(cutoff))
        original_dump = tuple(self.conn.iterdump())
        workflow = SQLiteNormalizedPeriodWorkflow(self.factory)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'Legacy source migrated'):
            workflow.save('2026-09', (UtilityPeriodInput('gas_dist'),))

        from adapters.legacy_recovery import recover_legacy_database

        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch("database_safety.user_state_dir", return_value=destination.parent / "state"):
            recover_legacy_database(Path(self.path), destination)
        with sqlite3.connect(destination) as snapshot:
            self.assertEqual((), tuple(snapshot.execute('SELECT household_id FROM household_archive_status')))
            self.assertEqual((), tuple(snapshot.execute('SELECT * FROM utility_provider_cutoffs')))
            recovered_families = source_state(snapshot)[1]
            self.assertEqual(baseline_families, recovered_families)
            self.assertEqual(baseline_digests, {name: (len(rows), digest(rows)) for name, (_, rows) in recovered_families.items()})
        self.assertEqual(household_after, household_ledger.get('account-gas'))
        restored_factory = db.connection_factory(destination)
        self.assertEqual(baseline_details, NormalizedPeriodReader(restored_factory).get_utility_details('2026-06', 'gas'))
        self.assertEqual(baseline_ledger, SQLiteAccountLedger(restored_factory).get('gas'))
        self.assertEqual(baseline_streams, SQLiteMetering(restored_factory).list_streams(self.household))
        restored = SQLiteNormalizedPeriodWorkflow(restored_factory)
        restored.save('2026-09', (UtilityPeriodInput('gas_dist'),))
        restored.record_billed('2026-09', (BilledUpdate('gas_dist', Decimal('42')),))
        SQLiteNormalizedTariffWorkflow(restored_factory).apply((RateUpdate('gas_dist', 'distribution', '2026-10-01', Decimal('4')),))
        SQLiteAccounts(restored_factory).save((AccountUpdate('gas_dist', 'restored-account'),))
        SQLiteQuantityDefaults(restored_factory).save((QuantityDefaultUpdate('gas_dist', 'distribution', Decimal('4')),))
        self.assertEqual(Decimal('4'), SQLiteQuantityDefaults(restored_factory).list()[('gas_dist', 'distribution')])
        ledger = SQLiteAccountLedger(restored_factory)
        ledger.append_payment('2026-09', 'gas_dist', Decimal('5'), '2026-09-10')
        payment = ledger.list_payments('2026-09', 'gas_dist')[-1]
        ledger.reverse_payment('2026-09', 'gas_dist', payment.id, 'correct')
        ledger.append_skip('2026-09', 'gas_dist')
        ledger.reverse_skip('2026-09', 'gas_dist', 'correct')
        ledger.append_adjustment('gas_dist', '2026-09', Decimal('3'), 'correct')
        adjustment = ledger.list_adjustments('gas_dist')[-1]
        ledger.reverse_adjustment('gas_dist', adjustment.id, 'correct')
        self.assertEqual(original_dump, tuple(self.conn.iterdump()))
        with sqlite3.connect(destination) as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM charges WHERE period='2026-09' AND service_key='gas_dist'"
            ).fetchone())

    def test_invalid_archive_and_existing_destination_are_rejected_without_publication(self):
        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import MigrationError

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            destination.write_bytes(b'preserve')
            with self.assertRaisesRegex(ValueError, 'exists'):
                recover_legacy_database(Path(self.path), destination)
            self.assertEqual(b'preserve', destination.read_bytes())
            destination.unlink()
            trigger = self.conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='household_migration_source_rows_update'").fetchone()[0]
            self.conn.execute('DROP TRIGGER household_migration_source_rows_update')
            self.conn.execute("UPDATE household_migration_source_rows SET payload='[\"sequence\",[[\"int\",\"01\"]]]' WHERE rowid=(SELECT rowid FROM household_migration_source_rows LIMIT 1)")
            self.conn.execute(trigger)
            self.conn.commit()
            with self.assertRaises(MigrationError):
                recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())

    def test_writer_contention_does_not_publish(self):
        from adapters.legacy_recovery import recover_legacy_database
        from database_safety import DatabaseWriterLock, DatabaseWriterLockError

        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            with DatabaseWriterLock(self.path):
                with self.assertRaises(DatabaseWriterLockError):
                    recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())
            with DatabaseWriterLock(destination):
                with self.assertRaises(DatabaseWriterLockError):
                    recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())

    def test_unmigrated_and_schema_drift_are_rejected(self):
        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import MigrationError

        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            with self.assertRaisesRegex(MigrationError, 'completed migration'):
                recover_legacy_database(Path(self.path), destination)
            self.conn.execute('ALTER TABLE accounts ADD COLUMN unexpected TEXT')
            self.conn.commit()
            with self.assertRaisesRegex(MigrationError, 'Unsupported schema'):
                recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())

    def test_prepublication_failure_releases_locks(self):
        from adapters.legacy_recovery import recover_legacy_database
        from database_safety import DatabaseWriterLock

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            with patch('adapters.legacy_recovery.os.link', side_effect=OSError('injected')):
                with self.assertRaisesRegex(OSError, 'injected'):
                    recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())
            with DatabaseWriterLock(self.path), DatabaseWriterLock(destination):
                pass

    def test_historical_utility_services_layout_is_restored(self):
        from dataclasses import replace

        from adapters.household_migration import inventory
        from adapters.legacy_recovery import recover_legacy_database
        from tests.test_household_migration_schema_compatibility import (
            SchemaCompatibilityTests,
        )

        historical = SchemaCompatibilityTests.historical(self)
        source = Path(self.path).with_name('historical.sqlite3')
        with sqlite3.connect(source) as file_connection:
            historical.backup(file_connection)
        with sqlite3.connect(source) as migrated:
            migrated.row_factory = sqlite3.Row
            migrated.execute('PRAGMA foreign_keys=ON')
            manifest = replace(self.manifest(), source_digest=inventory(migrated).source_digest)
            apply(migrated, manifest, preview(migrated, manifest))
        destination = source.with_name('historical-restored.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            recover_legacy_database(source, destination)
        with sqlite3.connect(destination) as restored:
            self.assertEqual(
                [r[1] for r in historical.execute('PRAGMA table_info(utility_services)')],
                [r[1] for r in restored.execute('PRAGMA table_info(utility_services)')],
            )

    def test_activated_meter_endpoint_can_be_submitted(self):
        from adapters.legacy_recovery import recover_legacy_database
        from core.period_workflow import NamedValue

        self.conn.execute("DELETE FROM meter_readings WHERE period='2026-07'")
        from adapters.sqlite_metering import authorized_write

        with authorized_write(self.conn, '2026-07', ('gas',), 'episode_save'):
            self.conn.execute("DELETE FROM charge_quantities WHERE period='2026-07'")
        self.conn.execute("DELETE FROM periods WHERE period='2026-07'")
        self.conn.execute("UPDATE metering_activations SET first_month='2026-05'")
        self.conn.commit()
        self.raw = self.mapping()
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            recover_legacy_database(Path(self.path), destination)
        factory = db.connection_factory(destination)
        workflow = SQLiteNormalizedPeriodWorkflow(factory, clock=lambda: date(2026, 7, 15))
        with factory() as conn:
            context = workflow.metering.period_context(conn, '2026-07', workflow.clock)
        workflow.save('2026-07', (
            UtilityPeriodInput('gas', readings=(NamedValue('main', Decimal('8')),)),
        ), expected_metering_context=context)
        details = NormalizedPeriodReader(factory).get_period_details('2026-07')
        from presentation.quick_report import build_quick_report
        self.assertTrue(build_quick_report(details))

    def test_archive_corruption_matrix_is_rejected(self):
        import json

        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import MigrationError

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        directory = Path(self.path).parent
        cases = ('missing-row', 'extra-row', 'unknown-family', 'wrong-pk', 'wrong-digest', 'missing-family')
        with patch('database_safety.user_state_dir', return_value=directory / 'state'):
            for case in cases:
                with self.subTest(case=case):
                    source = directory / f'{case}.sqlite3'
                    destination = directory / f'{case}-restored.sqlite3'
                    with sqlite3.connect(source) as copy:
                        self.conn.backup(copy)
                        trigger_names = ('household_migration_source_rows_delete',
                                         'household_migration_source_rows_update',
                                         'household_migration_source_rows_insert',
                                         'household_migration_runs_update')
                        triggers = [copy.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()[0] for name in trigger_names]
                        for name in trigger_names:
                            copy.execute('DROP TRIGGER ' + name)
                        if case == 'missing-row':
                            copy.execute('DELETE FROM household_migration_source_rows WHERE rowid=(SELECT rowid FROM household_migration_source_rows LIMIT 1)')
                        elif case == 'extra-row':
                            copy.execute("INSERT INTO household_migration_source_rows SELECT migration_id,source_table,'[\"sequence\",[[\"text\",\"extra\"]]]',payload FROM household_migration_source_rows LIMIT 1")
                        elif case == 'unknown-family':
                            copy.execute("UPDATE household_migration_source_rows SET source_table='unexpected' WHERE rowid=(SELECT rowid FROM household_migration_source_rows LIMIT 1)")
                        elif case == 'wrong-pk':
                            copy.execute("UPDATE household_migration_source_rows SET source_pk='[\"sequence\",[[\"text\",\"wrong\"]]]' WHERE rowid=(SELECT rowid FROM household_migration_source_rows LIMIT 1)")
                        else:
                            raw = json.loads(copy.execute('SELECT reconciliation FROM household_migration_runs').fetchone()[0])
                            if case == 'wrong-digest':
                                raw['inventory'][0]['source_digest'] = '0' * 64
                            else:
                                raw['inventory'].pop()
                            copy.execute('UPDATE household_migration_runs SET reconciliation=?', (json.dumps(raw),))
                        for trigger in triggers:
                            copy.execute(trigger)
                    with self.assertRaises(MigrationError):
                        recover_legacy_database(source, destination)
                    self.assertFalse(destination.exists())

    def test_destination_aliases_and_production_path_are_rejected(self):
        import os

        from adapters.legacy_recovery import recover_legacy_database

        source = Path(self.path)
        directory = source.parent
        hardlink = directory / 'hardlink.sqlite3'
        os.link(source, hardlink)
        dangling = directory / 'dangling.sqlite3'
        dangling.symlink_to(directory / 'missing.sqlite3')
        production = directory / 'production.sqlite3'
        with patch('adapters.legacy_recovery.paths.legacy_database_candidates', return_value=(production,)):
            for destination in (source, hardlink, dangling, production):
                with self.subTest(destination=destination):
                    with self.assertRaises(ValueError):
                        recover_legacy_database(source, destination)
        self.assertFalse(production.exists())

    def test_incomplete_or_multiple_runs_are_rejected(self):
        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import MigrationError

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        directory = Path(self.path).parent
        with patch('database_safety.user_state_dir', return_value=directory / 'state'):
            for case in ('incomplete', 'multiple'):
                with self.subTest(case=case):
                    source = directory / f'{case}.sqlite3'
                    destination = directory / f'{case}-restored.sqlite3'
                    with sqlite3.connect(source) as copy:
                        self.conn.backup(copy)
                        if case == 'multiple':
                            copy.execute("INSERT INTO household_migration_runs SELECT 'another',source_digest,mapping_digest,cutover_month,manifest_version,reconciliation,0 FROM household_migration_runs")
                        else:
                            trigger = copy.execute("SELECT sql FROM sqlite_master WHERE name='household_migration_runs_update'").fetchone()[0]
                            copy.execute('DROP TRIGGER household_migration_runs_update')
                            copy.execute('UPDATE household_migration_runs SET completed=0')
                            copy.execute(trigger)
                    with self.assertRaisesRegex(MigrationError, 'completed migration'):
                        recover_legacy_database(source, destination)
                    self.assertFalse(destination.exists())

    def test_published_database_is_retained_if_inode_lock_fails(self):
        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import MigrationError
        from database_safety import DatabaseWriterLock

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            with patch.object(DatabaseWriterLock, 'promote', side_effect=OSError('injected')):
                with self.assertRaisesRegex(MigrationError, 'Published database retained'):
                    recover_legacy_database(Path(self.path), destination)
            with sqlite3.connect(destination) as conn:
                self.assertEqual('ok', conn.execute('PRAGMA integrity_check').fetchone()[0])
            with self.assertRaisesRegex(ValueError, 'exists'):
                recover_legacy_database(Path(self.path), destination)
            with DatabaseWriterLock(self.path), DatabaseWriterLock(destination):
                pass

    def test_consistent_archive_with_foreign_key_violation_is_rejected(self):
        import json

        from adapters.legacy_recovery import recover_legacy_database
        from core.household_migration import (
            SOURCE_FAMILIES,
            MigrationError,
            mapping_digest,
            parse_manifest,
        )
        from tests.test_household_migration_schema_compatibility import digest, typed

        directory = Path(self.path).parent
        invalid = directory / 'invalid-baseline.sqlite3'
        with sqlite3.connect(invalid) as baseline:
            self.conn.backup(baseline)
            baseline.execute('PRAGMA foreign_keys=OFF')
            baseline.execute("UPDATE meter_readings SET channel_id=999999 WHERE period='2026-07' AND channel_id=900")
            family_payloads = []
            for name in sorted(SOURCE_FAMILIES):
                columns = list(baseline.execute(f'PRAGMA table_info("{name}")'))
                primary = tuple(row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5])
                order = ','.join(f'"{column}"' for column in primary) if primary else 'rowid'
                rows = tuple(tuple(row) for row in baseline.execute(f'SELECT * FROM "{name}" ORDER BY {order}'))
                family_payloads.append((name, primary, rows))
            invalid_source_digest = digest(tuple(family_payloads))
            invalid_family_digest = digest(next(rows for name, _, rows in family_payloads if name == 'meter_readings'))
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        source = directory / 'invalid-archive.sqlite3'
        destination = directory / 'invalid-restored.sqlite3'
        with sqlite3.connect(source) as copy:
            self.conn.backup(copy)
            trigger_names = ('household_migration_source_rows_update', 'household_migration_runs_update')
            triggers = [copy.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()[0] for name in trigger_names]
            for name in trigger_names:
                copy.execute('DROP TRIGGER ' + name)
            def encode(value):
                return json.dumps(typed(value), ensure_ascii=False, separators=(',', ':'))
            copy.execute('UPDATE household_migration_source_rows SET source_pk=?, payload=? WHERE source_table=? AND source_pk=?',
                         (encode(('2026-07', 999999)), encode(('2026-07', 999999, '4.00')),
                          'meter_readings', encode(('2026-07', 900))))
            result = json.loads(copy.execute('SELECT reconciliation FROM household_migration_runs').fetchone()[0])
            result['source_digest'] = invalid_source_digest
            result['manifest']['source_digest'] = invalid_source_digest
            result['mapping_digest'] = mapping_digest(parse_manifest(result['manifest']))
            next(item for item in result['inventory'] if item['family'] == 'meter_readings')['source_digest'] = invalid_family_digest
            copy.execute('UPDATE household_migration_runs SET source_digest=?, mapping_digest=?, reconciliation=?',
                         (invalid_source_digest, result['mapping_digest'], json.dumps(result)))
            for trigger in triggers:
                copy.execute(trigger)
        with patch('database_safety.user_state_dir', return_value=directory / 'state'):
            with self.assertRaisesRegex(MigrationError, 'foreign key'):
                recover_legacy_database(source, destination)
        self.assertFalse(destination.exists())
