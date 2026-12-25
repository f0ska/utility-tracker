import ctypes
import errno
import json
import os
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

import db
from adapters.settings import SettingsStore
from adapters.sqlite_backup_files import publish_snapshot, verify_existing_database
from adapters.sqlite_backups import SQLiteBackups
from application.backups import BackupContent, BackupError
from database_safety import (
    DatabaseWriterLock,
    validate_preview_database_path,
    validate_preview_database_paths,
)
from db_backup_registry import backup_registry_path
from paths import user_config_dir


class SQLiteBackupTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.original = self.root / "working.sqlite3"
        self.now = datetime(2026, 1, 15, 12)
        environment = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.registry = SQLiteBackups(clock=lambda: self.now)
        db.init_db(self.original, now=self.now, desktop=True)

    def _open(self, explicit=None):
        with self.registry.launch_guard():
            return self.registry.select(explicit, lambda: self.original)

    def _switch(self, outgoing, candidate):
        with (
            self.registry.launch_guard(),
            DatabaseWriterLock(outgoing.path),
            DatabaseWriterLock(candidate.path),
        ):
            return self.registry.commit_switch(outgoing, candidate)

    def test_schedule_migrates_theme_and_survives_first_standalone_relaunch(self):
        config = user_config_dir()
        config.mkdir(parents=True)
        legacy = config / "gtk-theme"
        legacy.write_text("dark\n", encoding="utf-8")
        settings = SettingsStore()
        self.assertEqual("dark", settings.theme())
        standalone = self._open(self.original)
        self.registry.bind(standalone).configure(True, 5)
        legacy.write_text("light\n", encoding="utf-8")
        self.assertEqual("dark", SettingsStore().theme())

        reopened = SQLiteBackups(clock=lambda: self.now)
        history = reopened.bind(self._open(self.original)).view()
        self.assertEqual((True, 5), (history.enabled, history.retention))

        settings.save_theme("auto")
        self.registry.bind(self._open()).configure(True, 2)
        self.assertEqual("auto", SettingsStore().theme())
        state = json.loads(backup_registry_path().read_text())
        self.assertEqual({"selected", "members", "pending", "monthly", "last_month"},
                         set(state[standalone.context]))
        saved = json.loads((config / "settings.json").read_text())
        self.assertEqual(
            {"theme": "auto", "backup_schedules": {
                standalone.context: {"enabled": True, "retention": 5},
                "default": {"enabled": True, "retention": 2},
            }},
            saved,
        )

    def test_competing_saves_preserve_theme_and_both_schedules(self):
        standalone = self._open(self.original)
        workflow = self.registry.bind(standalone)
        workflow.configure(True, 2)
        start = Barrier(2)

        def save_theme():
            start.wait(timeout=5)
            SettingsStore().save_theme("dark")

        def save_schedule():
            start.wait(timeout=5)
            self.registry.bind(self._open()).configure(True, 6)

        with ThreadPoolExecutor(max_workers=2) as pool:
            appearance = pool.submit(save_theme)
            schedule = pool.submit(save_schedule)
            appearance.result(timeout=5)
            schedule.result(timeout=5)

        self.assertEqual("dark", SettingsStore().theme())
        view = workflow.view()
        self.assertEqual((True, 2), (view.enabled, view.retention))
        default = self.registry.bind(self._open()).view()
        self.assertEqual((True, 6), (default.enabled, default.retention))

    def test_unsaved_or_invalid_schedule_cannot_prune_existing_snapshots(self):
        workflow = self.registry.bind(self._open())
        workflow.configure(True, 3)
        first = workflow.run_monthly()
        self.now = datetime(2026, 2, 15, 12)
        second = workflow.run_monthly()
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        with (
            patch("adapters.settings.replace", side_effect=PermissionError),
            self.assertRaises(BackupError),
        ):
            workflow.configure(True, 1)
        self.assertEqual(3, workflow.view().retention)
        (user_config_dir() / "settings.json").write_text('{"backup_schedules":', encoding="utf-8")
        self.assertFalse(workflow.view().enabled)
        self.assertIsNone(workflow.run_monthly())
        self.assertEqual((second, first), workflow.view().monthly)

    def test_online_snapshot_includes_committed_wal_and_preserves_live_connection(self):
        target = self.root / "manual.sqlite3"
        workflow = self.registry.bind(self._open())
        with closing(sqlite3.connect(self.original)) as live:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("CREATE TABLE marker (value TEXT)")
            live.execute("INSERT INTO marker VALUES ('committed')")
            live.commit()
            live.execute("INSERT INTO marker VALUES ('uncommitted')")
            with DatabaseWriterLock(self.original):
                self.assertEqual(target, workflow.create_manual(target).path)
                inventory = workflow.view()
                files = set(self.root.rglob("*"))
                current = workflow.copy_current()
            self.assertEqual(self.now, current.date)
            self.assertEqual(inventory, workflow.view())
            self.assertEqual(files, set(self.root.rglob("*")))
            in_memory = self.root / "in-memory.sqlite3"
            in_memory.write_bytes(current.content)
            with closing(sqlite3.connect(in_memory)) as copy:
                self.assertEqual([("committed",)], copy.execute("SELECT value FROM marker").fetchall())
            with closing(sqlite3.connect(target)) as copy:
                self.assertEqual([("committed",)], copy.execute("SELECT value FROM marker").fetchall())
                self.assertEqual(("delete",), copy.execute("PRAGMA journal_mode").fetchone())
            live.commit()
            self.assertEqual((2,), live.execute("SELECT COUNT(*) FROM marker").fetchone())
        self.assertEqual(0o600, target.stat().st_mode & 0o777)

    def test_downloaded_content_restores_beside_the_outgoing_database(self):
        selection = self._open()
        workflow = self.registry.bind(selection)
        with closing(sqlite3.connect(self.original)) as live:
            live.execute("CREATE TABLE marker (value TEXT)")
            live.commit()
            content = workflow.copy_current()
            live.execute("INSERT INTO marker VALUES ('later')")
            live.commit()
        files = set(self.root.iterdir())
        with DatabaseWriterLock(self.original):
            candidate = workflow.prepare_restore(content)
        self.assertEqual({candidate.path}, set(self.root.iterdir()) - files)
        with closing(sqlite3.connect(candidate.path)) as restored:
            self.assertEqual([], restored.execute("SELECT value FROM marker").fetchall())
        current = self._switch(selection, candidate)
        previous, = self.registry.bind(current).view().previous
        self.assertEqual(self.original, previous.path)

    def test_invalid_downloaded_content_changes_nothing(self):
        workflow = self.registry.bind(self._open())
        workflow.configure(False, 3)
        unrelated = self.root / "unrelated.sqlite3"
        with closing(sqlite3.connect(unrelated)) as connection:
            connection.execute("CREATE TABLE marker (value TEXT)")
        registry = json.loads(backup_registry_path().read_text())
        files = set(self.root.iterdir())
        for content in (b"not a database", unrelated.read_bytes()):
            with self.subTest(size=len(content)), self.assertRaises(BackupError):
                workflow.prepare_restore(BackupContent(content, self.now))
            self.assertEqual(registry, json.loads(backup_registry_path().read_text()))
            self.assertEqual(files, set(self.root.iterdir()))

    def test_invalid_restore_and_failed_publication_preserve_inputs_and_sidecars(self):
        workflow = self.registry.bind(self._open())
        bogus = self.root / "unrelated.sqlite3"
        with closing(sqlite3.connect(bogus)) as connection:
            connection.execute("CREATE TABLE marker (value TEXT)")
        with self.assertRaises(BackupError), DatabaseWriterLock(self.original):
            workflow.prepare_restore(bogus)
        self.assertEqual((), workflow.view().previous)
        target = self.root / "existing.sqlite3"
        sidecar = Path(f"{target}-wal")
        sidecar.write_text("keep")
        with self.assertRaises(BackupError), DatabaseWriterLock(self.original):
            workflow.create_manual(target)
        self.assertEqual("keep", sidecar.read_text())
        self.assertFalse(target.exists())
        sidecar.unlink()
        with (
            patch("adapters.sqlite_backup_files.os.link", side_effect=OSError("publication failure")),
            self.assertRaises(BackupError),
            DatabaseWriterLock(self.original),
        ):
            workflow.create_manual(target)
        self.assertFalse(target.exists())
        with (
            patch("adapters.sqlite_backup_files.os.link", side_effect=OSError("publication failure")),
            self.assertRaises(BackupError),
        ):
            workflow.copy_current()
        self.assertEqual([], list(self.root.glob(".utility-tracker-backup-*")))

    @unittest.skipUnless(sys.platform == "linux", "Substitutes the platform")
    def test_windows_snapshot_is_flushed_through_a_writable_handle(self):
        import fcntl

        flushed = []

        def flush(descriptor):
            if fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EBADF, "Bad file descriptor")
            flushed.append(descriptor)

        target = self.root / "manual.sqlite3"
        with (
            patch.object(sys, "platform", "win32"),
            patch("adapters.sqlite_backup_files.os.fsync", side_effect=flush),
            patch("adapters.sqlite_backup_files.os.link", side_effect=OSError(errno.EINVAL, "no hardlinks")),
        ):
            publish_snapshot(self.original, target)
        self.assertEqual(1, len(flushed))
        verify_existing_database(target)

    @unittest.skipUnless(sys.platform == "linux", "Linux no-replace rename")
    def test_manual_publication_without_hardlinks_and_with_competing_destination(self):
        workflow = self.registry.bind(self._open())
        target = self.root / "manual.sqlite3"

        def unsupported(_source, _destination):
            raise OSError(errno.EOPNOTSUPP, "hardlinks unavailable")

        with DatabaseWriterLock(self.original):
            with patch("adapters.sqlite_backup_files.os.link", side_effect=unsupported):
                self.assertEqual(target, workflow.create_manual(target).path)
            with closing(sqlite3.connect(target)) as snapshot:
                self.assertEqual(("ok",), snapshot.execute("PRAGMA integrity_check").fetchone())
            target.unlink()

            rename = ctypes.CDLL(None, use_errno=True).renameat2

            def competing(*arguments):
                target.write_text("competing file")
                return rename(*arguments)

            library = Mock()
            library.renameat2.side_effect = competing

            with (
                patch("adapters.sqlite_backup_files.os.link", side_effect=unsupported),
                patch("adapters.sqlite_backup_files.ctypes.CDLL", return_value=library),
                self.assertRaises(BackupError),
            ):
                workflow.create_manual(target)
            self.assertEqual("competing file", target.read_text())
        self.assertEqual([], list(self.root.glob(".utility-tracker-backup-*")))

    def test_switch_protects_both_siblings_and_deletes_only_unlocked_history(self):
        original = self._open(self.original)
        workflow = self.registry.bind(original)
        workflow.configure(True, 4)
        with DatabaseWriterLock(self.original):
            first = workflow.prepare_restore(self.original)
        current = self._switch(original, first)
        with DatabaseWriterLock(current.path):
            second = self.registry.bind(current).prepare_restore(current.path)
        current = self._switch(current, second)
        self.assertEqual(current.path, self._open(second.path).path)
        self.assertTrue(self.registry.bind(self._open(first.path)).view().enabled)
        self.assertEqual(original.path, self._open(original.path).path)
        for entry in (first, second):
            alias = entry.path.with_suffix(".hardlink")
            os.link(entry.path, alias)
            symlink = entry.path.with_suffix(".symlink")
            symlink.symlink_to(entry.path)
            for protected in (entry.path, symlink):
                with self.assertRaises(ValueError):
                    validate_preview_database_path(protected, ())
            for protected in (entry.path, symlink, alias):
                for arguments in ((protected, self.root / "preview"), (self.root / "preview", protected)):
                    with self.assertRaises(ValueError):
                        validate_preview_database_paths(*arguments, ())
        isolated = self.root / "isolated.sqlite3"
        self.assertEqual(isolated, validate_preview_database_path(isolated, ()))
        self.assertEqual((isolated, self.root / "other"), validate_preview_database_paths(isolated, self.root / "other", ()))
        workflow = self.registry.bind(current)
        previous = workflow.view().previous
        former = next(entry for entry in previous if entry.path == self.original)
        with DatabaseWriterLock(self.original), self.assertRaises(BackupError):
            workflow.delete(former)
        workflow.delete(former)
        self.assertFalse(self.original.exists())
        with self.assertRaises(BackupError):
            workflow.delete(former)
        self.assertTrue(second.path.exists())
        self.assertTrue(first.path.exists())

    def test_monthly_retries_and_prunes_owned_entries_only(self):
        workflow = self.registry.bind(self._open())
        self.assertIsNone(workflow.run_monthly())
        workflow.configure(True, 3)
        with patch("adapters.sqlite_backup_files.os.link", side_effect=OSError("publication failure")):
            with self.assertRaises(BackupError):
                workflow.run_monthly()
        self.assertEqual((), workflow.view().monthly)
        january = workflow.run_monthly()
        assert january is not None
        self.assertIsNone(workflow.run_monthly())
        manual = workflow.create_manual(january.path.with_name("manual.sqlite3"))
        self.now = datetime(2026, 2, 1)
        february = workflow.run_monthly()
        assert february is not None
        workflow.configure(True, 1)
        self.assertEqual((february,), workflow.view().monthly)
        self.assertFalse(january.path.exists())
        self.assertTrue(manual.path.is_file())

    def test_monthly_uses_state_when_application_data_is_unavailable(self):
        workflow = self.registry.bind(self._open())
        workflow.configure(True, 1)
        blocked_data = self.root / "data" / "utilitytracker"
        blocked_data.parent.mkdir()
        blocked_data.touch()
        january = workflow.run_monthly()
        assert january is not None
        self.assertTrue(january.path.is_relative_to(backup_registry_path().parent))

        blocked_data.unlink()
        self.now = datetime(2026, 2, 1)
        february = workflow.run_monthly()
        assert february is not None
        self.assertTrue(february.path.is_relative_to(blocked_data))
        self.assertEqual((february,), workflow.view().monthly)
        self.assertFalse(january.path.exists())

    def test_default_recovery_retains_selection_until_confirmed_return(self):
        default = self._open()
        workflow = self.registry.bind(default)
        candidate = workflow.prepare_restore(default.path)
        current = self._switch(default, candidate)
        current.path.unlink()
        recovery = self._open()
        self.assertEqual(current.path, recovery.path)
        self.assertIsNotNone(recovery.reason)
        workflow = self.registry.bind(recovery)
        previous, = workflow.view().previous
        returned = self._switch(recovery, workflow.prepare_switch(previous))
        self.assertEqual(self.original, returned.path)
        self.assertEqual(self.original, self._open().path)

    def test_replacement_cannot_inherit_standalone_history_or_be_deleted_from_it(self):
        original = self._open(self.original)
        restored = self.registry.bind(original).prepare_restore(self.original)
        current = self._switch(original, restored)
        workflow = self.registry.bind(current)
        previous, = workflow.view().previous
        replacement = self.root / "replacement.sqlite3"
        db.init_db(replacement, now=self.now, desktop=True)
        replacement.replace(self.original)
        self.assertEqual((), self.registry.bind(self._open(self.original)).view().previous)
        with self.assertRaises(BackupError):
            workflow.delete(previous)
        with self.assertRaises(BackupError):
            workflow.prepare_switch(previous)
        self.assertTrue(self.original.exists())

    def test_packaged_qt_and_its_aliases_cannot_be_managed(self):
        packaged = self.root / "data" / "utilitytracker-qt" / "utility_tracker.db"
        packaged.parent.mkdir(parents=True)
        db.init_db(packaged, now=self.now, desktop=True)
        alias = self.root / "alias"
        os.link(packaged, alias)
        symlink = self.root / "symlink"
        symlink.symlink_to(packaged)
        workflow = self.registry.bind(self._open())
        for candidate in (packaged, alias, symlink):
            self.assertFalse(self._open(candidate).available)
            with self.assertRaises(BackupError):
                workflow.prepare_restore(candidate)
            with self.assertRaises(BackupError):
                workflow.create_manual(candidate)
