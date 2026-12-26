"""Recovery preserves the archived legacy workspace as a usable database."""
import errno
import sqlite3
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import db
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_migration import apply, preview
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.sqlite_account_ledger import read_source_account_ledger
from core.metering import ChannelValue
from core.service_catalogue import ProviderCutoff
from tests.metering_store import MeterStore
from tests.test_household_migration import MigrationFixture


class LegacyRecoveryTests(MigrationFixture):
    def test_recovered_database_accepts_source_format_writes(self):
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
        baseline_ledger = read_source_account_ledger(self.conn, 'gas')
        baseline_streams = MeterStore(self.factory).list_streams(self.household)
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
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'Legacy source migrated'):
            self.conn.execute("INSERT INTO periods VALUES ('2026-09')")
        self.conn.rollback()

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
        self.assertEqual(baseline_streams, MeterStore(restored_factory).list_streams(self.household))
        self.assertEqual(original_dump, tuple(self.conn.iterdump()))
        with restored_factory() as conn:
            self.assertEqual(baseline_ledger, read_source_account_ledger(conn, 'gas'))
            self.assertEqual(1, conn.execute('PRAGMA foreign_keys').fetchone()[0])
            self.assertEqual(21, conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0])
            self.assertEqual(2, conn.execute('SELECT version FROM metering_schema_versions').fetchone()[0])
            self.assertEqual((), tuple(conn.execute('SELECT * FROM household_workspace_state')))
            component = conn.execute("""
                SELECT id FROM tariff_components
                WHERE service_key='gas_dist' AND key='distribution'
            """).fetchone()[0]
            conn.execute("INSERT INTO periods VALUES ('2026-09')")
            conn.execute("""
                INSERT INTO charges(period,service_key,calculated,billed,paid,status)
                VALUES ('2026-09','gas_dist','4','42','0',0)
            """)
            conn.execute("INSERT INTO tariff_rates VALUES (?,'2026-10-01','4')", (component,))
            conn.execute("UPDATE accounts SET account_number='restored-account' WHERE service_name='gas_dist'")
            conn.execute("""
                INSERT INTO quantity_defaults VALUES (?,'4')
                ON CONFLICT(component_id) DO UPDATE SET value=excluded.value
            """, (component,))
            payment = conn.execute("""
                INSERT INTO account_payments(account_key, period, amount, paid_date, source_service_key)
                VALUES ('gas_dist','2026-09','5','2026-09-10','gas_dist') RETURNING id
            """).fetchone()[0]
            skip = conn.execute("""
                INSERT INTO charge_skips(period,service_key) VALUES ('2026-09','gas_dist') RETURNING id
            """).fetchone()[0]
            adjustment = conn.execute("""
                INSERT INTO account_balance_adjustments(account_key,period,amount,reason)
                VALUES ('gas_dist','2026-09','3','record') RETURNING id
            """).fetchone()[0]
            for table, column, identity in (
                ('account_payment_reversals', 'payment_id', payment),
                ('charge_skip_reversals', 'skip_id', skip),
                ('account_balance_adjustment_reversals', 'adjustment_id', adjustment),
            ):
                conn.execute(f"INSERT INTO {table}({column},reason) VALUES (?,'correct')", (identity,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(f"UPDATE {table} SET reason='overwrite' WHERE {column}=?", (identity,))
            self.assertEqual((), tuple(conn.execute('PRAGMA foreign_key_check')))
            conn.commit()

        details = NormalizedPeriodReader(restored_factory).get_utility_details('2026-09', 'gas_dist')
        assert details is not None
        self.assertEqual(Decimal('42'), details.billed)
        self.assertEqual('restored-account', details.account_number)
        with restored_factory() as conn:
            self.assertEqual('4', conn.execute("SELECT value FROM quantity_defaults WHERE component_id=?", (component,)).fetchone()[0])
            self.assertEqual('4', conn.execute("SELECT value FROM tariff_rates WHERE component_id=? AND effective_from='2026-10-01'", (component,)).fetchone()[0])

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
            with patch('database_safety.os.link', side_effect=OSError('injected')):
                with self.assertRaisesRegex(OSError, 'injected'):
                    recover_legacy_database(Path(self.path), destination)
            self.assertFalse(destination.exists())
            with DatabaseWriterLock(self.path), DatabaseWriterLock(destination):
                pass

    @unittest.skipUnless(sys.platform == 'linux', 'Linux no-replace rename')
    def test_recovered_database_is_published_on_a_drive_without_hard_links(self):
        from adapters.legacy_recovery import recover_legacy_database

        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with (
            patch('database_safety.user_state_dir', return_value=destination.parent / 'state'),
            patch('os.link', side_effect=OSError(errno.EPERM, 'no hardlinks')),
        ):
            recover_legacy_database(Path(self.path), destination)
        self.assertTrue(destination.is_file())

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
        from adapters.metering_provenance import encode_episode
        from core.period_workflow import (
            EpisodeChargeProvenance,
            MeterReadingSnapshot,
            NamedValue,
        )

        self.conn.execute("DELETE FROM meter_readings WHERE period='2026-07'")
        self.conn.execute("INSERT INTO metering_write_scope VALUES ('gas','2026-07','episode_save')")
        self.conn.execute("DELETE FROM charge_quantities WHERE period='2026-07'")
        self.conn.execute("DELETE FROM metering_write_scope")
        self.conn.execute("DELETE FROM periods WHERE period='2026-07'")
        self.conn.execute("UPDATE metering_activations SET first_month='2026-05'")
        self.conn.execute("INSERT INTO metering_reading_months VALUES ('old','2026-05')")
        self.conn.execute("INSERT INTO metering_episode_values VALUES ('old','real-gas','monthly','2026-05','main','100')")
        self.conn.execute("UPDATE metering_streams SET revision=revision+1 WHERE stream_id='real-gas'")
        self.conn.commit()
        stream = MeterStore(self.factory).load_stream('real-gas')
        component, channel, title, unit = self.conn.execute("""
            SELECT t.id, c.id, c.title, c.unit
            FROM tariff_components t JOIN meter_channels c ON t.channel_id=c.id
            WHERE t.service_key='gas' AND t.key='usage'
        """).fetchone()
        provenance = EpisodeChargeProvenance(
            self.household, stream.stream, stream.episodes, '2026-05', stream.revision,
            ((component, 'usage', 'metered', channel, 'main'),),
            ((channel, 'main', title, unit, 'main'),),
            (NamedValue('main', Decimal('5.5')),), (NamedValue('usage', Decimal('5.5')),), 'new',
            (MeterReadingSnapshot('main', title, unit, Decimal('3.5'), None),),
        )
        self.conn.execute("""
            UPDATE metering_charge_provenance SET source_kind='episodes', payload=?
            WHERE period='2026-06' AND service_key='gas'
        """, (encode_episode(provenance, '2026-06'),))
        self.conn.commit()
        self.raw = self.mapping()
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('recovered.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            recover_legacy_database(Path(self.path), destination)
        factory = db.connection_factory(destination)
        details = NormalizedPeriodReader(factory).get_utility_details('2026-06', 'gas')
        assert details is not None
        self.assertEqual(provenance, details.episode_provenance)
        self.assertEqual(provenance.submission_readings, details.readings)
        with factory() as conn:
            active_channel = conn.execute("SELECT legacy_channel_id FROM metering_legacy_channels WHERE service_key='gas'").fetchone()[0]
            self.assertEqual(('real-gas', '2026-05', 'manual'), tuple(conn.execute(
                "SELECT stream_id,first_month,baseline_source FROM metering_activations"
            ).fetchone()))
            conn.execute("INSERT INTO periods VALUES ('2026-07')")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'Activated metering requires episode authority'):
                conn.execute("INSERT INTO meter_readings VALUES ('2026-07',?,'8')", (active_channel,))
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'Activated metering requires episode authority'):
                conn.execute("INSERT INTO charges VALUES ('2026-07','gas','1',NULL,'0',0,NULL)")
            conn.execute("INSERT INTO metering_write_scope VALUES ('gas','2026-07','episode_save')")
            conn.execute("INSERT INTO charges VALUES ('2026-07','gas','1',NULL,'0',0,NULL)")
            conn.execute("INSERT INTO metering_reading_months VALUES ('new','2026-07')")
            conn.execute("INSERT INTO metering_episode_values VALUES ('new','real-gas','monthly','2026-07','main','8')")
            conn.execute("UPDATE metering_streams SET revision=revision+1 WHERE stream_id='real-gas'")
            conn.execute("DELETE FROM metering_write_scope")
            self.assertEqual((), tuple(conn.execute('PRAGMA foreign_key_check')))
            conn.commit()
        episode = MeterStore(factory).load_stream('real-gas').episodes[-1]
        self.assertEqual('2026-07', episode.readings[-1].month)
        self.assertEqual((ChannelValue('main', Decimal('8')),), episode.readings[-1].values)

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
