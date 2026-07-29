import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup,
)


@unittest.skipUnless(os.name == "posix", "fcntl lock is a POSIX gate")
class DatabaseWriterLockTests(unittest.TestCase):
    def test_same_inode_alias_cannot_be_locked_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "database.sqlite3"
            alias = root / "alias.sqlite3"
            database.touch()
            os.link(database, alias)
            first = DatabaseWriterLock(database, root / "locks")
            second = DatabaseWriterLock(alias, root / "locks")
            first.acquire()
            try:
                self.assertEqual(first.lock_path, second.lock_path)
                with self.assertRaisesRegex(
                    DatabaseWriterLockError,
                    "already open",
                ):
                    second.acquire()
            finally:
                first.release()

            second.acquire()
            second.release()


class DatabaseBackupTests(unittest.TestCase):
    def test_backup_is_consistent_and_restore_drill_leaves_only_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            destination = root / "preview.sqlite3"
            with sqlite3.connect(source) as connection:
                connection.execute(
                    "CREATE TABLE facts (value TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO facts (value) VALUES ('збережено')"
                )

            result = create_verified_database_backup(source, destination)

            self.assertEqual(destination, result)
            with sqlite3.connect(destination) as connection:
                self.assertEqual(
                    [("збережено",)],
                    connection.execute("SELECT value FROM facts").fetchall(),
                )
                self.assertEqual(
                    "ok",
                    connection.execute("PRAGMA integrity_check").fetchone()[0],
                )
            self.assertEqual(
                {"source.sqlite3", "preview.sqlite3"},
                {path.name for path in root.iterdir()},
            )

    def test_existing_destination_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            destination = root / "preview.sqlite3"
            source.touch()
            destination.write_text("keep", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "already exists"):
                create_verified_database_backup(source, destination)
            self.assertEqual("keep", destination.read_text(encoding="utf-8"))
