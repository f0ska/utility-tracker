"""Offline file rehearsal and source-preservation contract."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import household_migration as cli
from core.household_migration import MigrationError
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
    validate_preview_database_paths,
)
from household_migration import main, prepare_copy, run
from tests.test_household_migration import MigrationFixture


class RehearsalTests(MigrationFixture):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        state = patch('database_safety.user_state_dir', return_value=self.root / 'state')
        state.start()
        self.addCleanup(state.stop)
        self.manifest_file = self.root / 'manifest.json'
        self.manifest_file.write_text(json.dumps(self.raw), encoding='utf-8')

    def assert_output_released(self, output):
        with DatabaseWriterLock(output):
            pass
        if output.exists():
            alias = output.with_suffix('.alias')
            if not alias.exists():
                os.link(output, alias)
            with DatabaseWriterLock(alias):
                pass

    def assert_output_contended(self, output):
        with self.assertRaises(DatabaseWriterLockError):
            with DatabaseWriterLock(output):
                self.fail('Competing destination writer acquired the lock')
        alias = output.with_suffix('.alias')
        if not alias.exists():
            os.link(output, alias)
        with self.assertRaises(DatabaseWriterLockError):
            with DatabaseWriterLock(alias):
                self.fail('Competing inode writer acquired the lock')

    def test_preheld_absent_output_lock_rejects_before_creation(self):
        output = self.root / 'locked.db'
        with DatabaseWriterLock(output):
            with self.assertRaises(DatabaseWriterLockError):
                run('inventory', Path(self.path), output)
            self.assertFalse(output.exists())
            with self.assertRaises(SystemExit) as caught:
                main(['inventory', '--source', str(self.path), '--destination', str(output)])
            self.assertEqual(1, caught.exception.code)
        self.assert_output_released(output)

    def test_lock_held_during_preview_and_apply_and_released_on_success(self):
        output = self.root / 'preview.db'
        original_preview = cli.preview
        original_apply = cli.apply
        connections = []

        def checked_preview(connection, manifest):
            connections.append(connection)
            self.assert_output_contended(output)
            return original_preview(connection, manifest)

        with patch.object(cli, 'preview', side_effect=checked_preview):
            prepared = run('preview', Path(self.path), output, self.manifest_file)
        self.assert_output_released(output)
        expected = self.root / 'preview.json'
        expected.write_text(json.dumps(prepared), encoding='utf-8')
        output = self.root / 'applied.db'

        def checked_apply(connection, manifest, prepared):
            connections.append(connection)
            self.assert_output_contended(output)
            return original_apply(connection, manifest, prepared)

        with patch.object(cli, 'apply', side_effect=checked_apply):
            result = run('rehearse', Path(self.path), output, self.manifest_file, expected)
        self.assertTrue(result['completed'])
        self.assert_output_released(output)
        for connection in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')

    def test_backup_failure_releases_absent_path_lock(self):
        output = self.root / 'failed-backup.db'
        with patch.object(cli, 'create_verified_database_backup_canonical',
                          side_effect=OSError('backup failed')):
            with self.assertRaisesRegex(OSError, 'backup failed'):
                run('inventory', Path(self.path), output)
        self.assertFalse(output.exists())
        self.assert_output_released(output)

    def test_promotion_contention_releases_destination_path_lock(self):
        output = self.root / 'failed-promote.db'
        backup = cli.create_verified_database_backup_canonical
        competitor = None

        def backup_with_inode_writer(source, destination):
            nonlocal competitor
            result = backup(source, destination)
            alias = output.with_suffix('.alias')
            os.link(output, alias)
            competitor = DatabaseWriterLock(alias)
            competitor.acquire()
            return result

        try:
            with patch.object(cli, 'create_verified_database_backup_canonical',
                              side_effect=backup_with_inode_writer):
                with self.assertRaises(DatabaseWriterLockError):
                    run('inventory', Path(self.path), output)
        finally:
            if competitor is not None:
                competitor.release()
        self.assert_output_released(output)

    def test_connection_open_failure_releases_both_output_locks(self):
        output = self.root / 'failed-open.db'
        connect = sqlite3.connect

        def fail_destination_open(database, *args, **kwargs):
            if database == output:
                raise sqlite3.OperationalError('open failed')
            return connect(database, *args, **kwargs)

        with patch('household_migration.sqlite3.connect', side_effect=fail_destination_open):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'open failed'):
                run('inventory', Path(self.path), output)
        self.assert_output_released(output)

    def test_source_writer_lock_is_not_required(self):
        before = tuple(self.conn.iterdump())
        output = self.root / 'source-locked.db'
        with DatabaseWriterLock(self.path):
            with prepare_copy(Path(self.path), output) as connection:
                self.assertEqual('ok', connection.execute('PRAGMA integrity_check').fetchone()[0])
                self.assert_output_contended(output)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.assert_output_released(output)

    def test_initialization_failure_closes_connection_and_releases_lock(self):
        output = self.root / 'failed-init.db'
        captured = []

        def fail_initialize(connection):
            captured.append(connection)
            self.assert_output_contended(output)
            raise MigrationError('initialization failed')

        with patch.object(cli.db_households, 'initialize', side_effect=fail_initialize):
            with self.assertRaisesRegex(MigrationError, 'initialization failed'):
                with prepare_copy(Path(self.path), output):
                    self.fail('Invalid initialization yielded a connection')
        with self.assertRaises(sqlite3.ProgrammingError):
            captured[0].execute('SELECT 1')
        self.assert_output_released(output)

    def test_preview_apply_and_final_check_failures_close_and_unlock(self):
        prepared = run('preview', Path(self.path), self.root / 'expected.db', self.manifest_file)
        expected = self.root / 'expected.json'
        expected.write_text(json.dumps(prepared), encoding='utf-8')
        for phase in ('preview', 'apply', 'final-check'):
            with self.subTest(phase=phase):
                output = self.root / f'failed-{phase}.db'
                captured = []
                original_apply = cli.apply

                def fail(connection, *args):
                    captured.append(connection)
                    self.assert_output_contended(output)
                    if phase == 'final-check':
                        result = original_apply(connection, *args)
                        connection.set_authorizer(
                            lambda action, arg1, arg2, database, trigger:
                            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_PRAGMA
                            and arg1 == 'integrity_check' else sqlite3.SQLITE_OK
                        )
                        return result
                    raise MigrationError(f'{phase} failed')

                target = 'preview' if phase == 'preview' else 'apply'
                with patch.object(cli, target, side_effect=fail):
                    with self.assertRaises((MigrationError, sqlite3.DatabaseError)):
                        run('rehearse', Path(self.path), output, self.manifest_file, expected)
                with self.assertRaises(sqlite3.ProgrammingError):
                    captured[0].execute('SELECT 1')
                self.assert_output_released(output)

    def test_backup_preview_migrate_restore_preserves_original(self):
        before = tuple(self.conn.iterdump())
        prepared = run('preview', Path(self.path), self.root / 'preview.db', self.manifest_file)
        self.assertEqual([], prepared['diagnostics'])
        expected = self.root / 'preview.json'
        expected.write_text(json.dumps(prepared), encoding='utf-8')
        result = run('rehearse', Path(self.path), self.root / 'migrated.db', self.manifest_file, expected)
        self.assertTrue(result['completed'])
        self.assertEqual(prepared['inventory'], list(result['inventory']))
        self.assertEqual(5, next(row['target_count'] for row in prepared['inventory'] if row['family'] == 'periods'))
        self.assertEqual(0, sum(row['unexplained_count'] for row in result['inventory']))
        self.assertEqual(before, tuple(self.conn.iterdump()))
        restored = create_verified_database_backup_canonical(Path(self.path), self.root / 'restored.db')
        with sqlite3.connect(restored) as connection:
            self.assertEqual(before, tuple(connection.iterdump()))
            self.assertEqual('ok', connection.execute('PRAGMA integrity_check').fetchone()[0])
            self.assertEqual([], connection.execute('PRAGMA foreign_key_check').fetchall())

    def test_stale_preview_rejects_and_preserves_source(self):
        prepared = run('preview', Path(self.path), self.root / 'preview.db', self.manifest_file)
        expected = self.root / 'preview.json'
        expected.write_text(json.dumps(prepared), encoding='utf-8')
        self.conn.execute("UPDATE accounts SET account_number='changed' WHERE service_name='gas'")
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(MigrationError, 'Stale preview'):
            run('rehearse', Path(self.path), self.root / 'failed.db', self.manifest_file, expected)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        with sqlite3.connect(self.root / 'failed.db') as connection:
            self.assertEqual(0, connection.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])

    def test_existing_destination_and_alias_reject_without_source_changes(self):
        before = tuple(self.conn.iterdump())
        existing = self.root / 'existing.db'
        existing.write_text('keep', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            run('inventory', Path(self.path), existing)
        alias = self.root / 'alias.db'
        os.link(self.path, alias)
        with self.assertRaisesRegex(ValueError, 'distinct'):
            run('inventory', Path(self.path), alias)
        symlink = self.root / 'symlink.db'
        symlink.symlink_to(self.path)
        with self.assertRaisesRegex(ValueError, 'aliases'):
            run('inventory', Path(self.path), symlink)
        with self.assertRaisesRegex(ValueError, 'production'):
            validate_preview_database_paths(alias, self.root / 'new.db', (Path(self.path),))
        self.assertEqual('keep', existing.read_text(encoding='utf-8'))
        self.assertEqual(before, tuple(self.conn.iterdump()))


class BackupVerificationTests(unittest.TestCase):
    def test_foreign_key_failure_does_not_publish_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source?#.db'
            with sqlite3.connect(source) as connection:
                connection.execute('CREATE TABLE parent(id INTEGER PRIMARY KEY)')
                connection.execute('CREATE TABLE child(id INTEGER REFERENCES parent(id))')
                connection.execute('INSERT INTO child VALUES (1)')
            with self.assertRaisesRegex(ValueError, 'foreign key'):
                create_verified_database_backup_canonical(source, root / 'backup.db')
            self.assertEqual({'source?#.db'}, {p.name for p in root.iterdir()})
