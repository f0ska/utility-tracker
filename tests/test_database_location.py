"""Selection and relocation of the default working database."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import db
import relocate_database
from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups
from database_safety import DatabaseWriterLock
from db_backup_registry import backup_registry_path
from db_location import DatabaseLocationError, working_database_path
from paths import project_path


class DatabaseLocationFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project" / "utility_tracker.db"
        self.temporary = self.root / "tmp" / "utilitytracker" / "utility_tracker.db"
        self.default = self.root / "data" / "utilitytracker" / "utility_tracker.db"
        self.project.parent.mkdir()
        self.temporary.parent.mkdir(parents=True)
        for replacement in (
            patch.dict(os.environ, {
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "XDG_DATA_HOME": str(self.root / "data"),
                "XDG_STATE_HOME": str(self.root / "state"),
            }),
            patch("paths.project_path", lambda *parts: str(self.project.parent.joinpath(*parts))),
            patch("tempfile.tempdir", str(self.root / "tmp")),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)

    def create(self, path, marker="data"):
        path.parent.mkdir(parents=True, exist_ok=True)
        db.init_db(path, desktop=True)
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("INSERT INTO normalized_state(key, value) VALUES ('marker', ?)", (marker,))
            connection.commit()

    def marker(self, path):
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute("SELECT value FROM normalized_state WHERE key='marker'").fetchone()[0]

    def registry(self):
        return json.loads(backup_registry_path().read_text(encoding="utf-8"))

    def relocate(self, expected):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(expected, relocate_database.main([]), output.getvalue())
        return output.getvalue()


class DatabaseSelectionTests(DatabaseLocationFixture):
    def test_new_installation_uses_the_data_directory_or_fails(self):
        self.assertEqual(self.default, working_database_path())
        self.assertFalse(self.default.exists())
        self.default.parent.rmdir()
        self.default.parent.touch()
        with self.assertRaisesRegex(OSError, str(self.default.parent)):
            working_database_path()
        self.assertEqual([], list(self.project.parent.iterdir()))
        self.assertEqual([], list(self.temporary.parent.iterdir()))

    def test_a_database_in_an_old_location_blocks_the_default_one(self):
        for old in (self.project, self.temporary):
            with self.subTest(old=old):
                old.touch()
                with self.assertRaises(DatabaseLocationError) as missing:
                    working_database_path()
                self.assertIn(str(old), str(missing.exception))
                self.assertIn(project_path("relocate_database.py"), str(missing.exception))
                with patch("paths.sys.frozen", True, create=True):
                    self.assertEqual(self.default, working_database_path())
                self.assertFalse(self.default.exists())

                self.default.parent.mkdir(parents=True, exist_ok=True)
                self.default.touch()
                with self.assertRaises(DatabaseLocationError) as conflict:
                    working_database_path()
                self.assertIn(str(old), str(conflict.exception))
                self.assertIn(str(self.default), str(conflict.exception))

                with patch("paths.sys.frozen", True, create=True):
                    self.assertEqual(self.default, working_database_path())
                old.unlink()
                self.assertEqual(self.default, working_database_path())
                self.default.unlink()


class DatabaseRelocationTests(DatabaseLocationFixture):
    def test_relocation_keeps_source_history_and_schedule(self):
        self.create(self.project)
        registry = SQLiteBackups()
        workflow = registry.bind(registry.select(None, lambda: self.project))
        workflow.configure(True, 5)
        monthly = workflow.run_monthly()
        assert monthly is not None
        before = self.project.read_bytes()
        outgoing = self.registry()["default"]

        self.relocate(0)

        context = self.registry()["default"]
        self.assertEqual(before, self.project.read_bytes())
        self.assertEqual("data", self.marker(self.default))
        self.assertEqual(str(self.default), context["selected"])
        self.assertEqual({}, context["pending"])
        self.assertEqual({str(self.project), str(self.default)}, set(context["members"]))
        self.assertEqual((outgoing["monthly"], outgoing["last_month"]), (context["monthly"], context["last_month"]))
        self.assertEqual((True, 5), SettingsStore().schedule("default"))
        self.assertEqual(self.default, SQLiteBackups().select(None, self.fail).path)

        self.relocate(0)
        self.assertEqual(context, self.registry()["default"])

    def test_source_is_the_recorded_selection_then_the_old_search_order(self):
        self.create(self.temporary, "temporary")
        self.create(self.project, "project")
        with DatabaseWriterLock(self.project):
            self.assertIn("already open", self.relocate(1))
        self.assertFalse(backup_registry_path().exists())
        self.assertFalse(self.default.exists())
        self.relocate(0)
        self.assertEqual("project", self.marker(self.default))

        # A later default selection wins over the files left in the old locations.
        registry = SQLiteBackups()
        selection = registry.select(None, lambda: self.default)
        with DatabaseWriterLock(self.default):
            restored = registry.bind(selection).prepare_restore(self.temporary)
            with registry.launch_guard():
                registry.commit_switch(selection, restored)
        self.default.unlink()
        self.relocate(0)
        self.assertEqual("temporary", self.marker(self.default))

    def test_refusals_change_nothing(self):
        self.assertIn(str(self.default), self.relocate(0))
        self.assertFalse(backup_registry_path().exists())

        with closing(sqlite3.connect(self.project)) as connection:
            connection.execute("CREATE TABLE foreign_data(value)")
        self.assertIn("не містить", self.relocate(1))
        self.assertFalse(self.default.exists())
        self.assertFalse(backup_registry_path().exists())
        self.project.unlink()

        self.create(self.project)
        self.create(self.default, "other")
        message = self.relocate(1)
        self.assertIn(str(self.project), message)
        self.assertIn(str(self.default), message)
        self.assertEqual("other", self.marker(self.default))
        self.assertFalse(backup_registry_path().exists())

        self.default.unlink()
        registry = SQLiteBackups()
        registry.bind(registry.select(None, lambda: self.project)).configure(False, 3)
        before = backup_registry_path().read_bytes()
        self.create(self.root / "replacement.db")
        os.replace(self.root / "replacement.db", self.project)
        self.assertIn("замінена", self.relocate(1))
        self.project.unlink()
        self.assertIn("відсутня", self.relocate(1))
        self.assertEqual(before, backup_registry_path().read_bytes())
        self.assertFalse(self.default.exists())

    def test_interruption_before_publication_is_completed_by_a_rerun(self):
        self.create(self.project)
        with (
            patch("adapters.sqlite_backup_files.os.link", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            relocate_database.main([])
        self.assertIn(str(self.default), self.registry()["default"]["pending"])
        self.assertEqual(self.project, SQLiteBackups().select(None, self.fail).path)
        self.relocate(0)
        self.assertEqual(self.default, SQLiteBackups().select(None, self.fail).path)

    def test_interruption_before_the_switch_keeps_the_published_copy_unused(self):
        self.create(self.project)
        with (
            patch("adapters.sqlite_backups.SQLiteBackups.commit_switch", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            relocate_database.main([])
        published = self.default.read_bytes()
        self.assertEqual(self.project, SQLiteBackups().select(None, self.fail).path)
        self.assertIn(str(self.default), self.relocate(1))
        self.assertEqual(published, self.default.read_bytes())
        self.default.rename(self.root / "aside.db")
        self.relocate(0)
        self.assertEqual(self.default, SQLiteBackups().select(None, self.fail).path)
