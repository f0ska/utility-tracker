import errno
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import database_safety
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
)


class DatabaseWriterLockTests(unittest.TestCase):
    def test_same_inode_alias_cannot_be_locked_twice_and_preserves_lock_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "database.sqlite3"
            database.touch()
            relative = root / "alias.sqlite3"
            os.link(database, relative)
            first = DatabaseWriterLock(database, root / "locks")
            second = DatabaseWriterLock(relative, root / "locks")
            first.acquire()
            try:
                self.assertEqual(root / "locks", first.lock_path.parent)
                for path in (first.lock_path, first.path_lock_path):
                    self.assertEqual(
                        {"pid": os.getpid(), "database": str(database.resolve())},
                        json.loads(path.read_text(encoding="utf-8")),
                    )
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

    def test_different_paths_can_be_locked_concurrently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = DatabaseWriterLock(root / "one.sqlite3", root / "locks")
            second = DatabaseWriterLock(root / "two.sqlite3", root / "locks")
            first.acquire()
            try:
                second.acquire()
            finally:
                second.release()
                first.release()

    def test_absent_path_lock_promotes_to_new_inode_without_unlock_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "database.sqlite3"
            first = DatabaseWriterLock(database, root / "locks")
            first.acquire()
            try:
                database.touch()
                first.promote()
                second = DatabaseWriterLock(database, root / "locks")
                with self.assertRaises(DatabaseWriterLockError):
                    second.acquire()
            finally:
                first.release()
            second.acquire()
            second.release()

    def test_existing_contender_is_blocked_by_path_lock_before_promotion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "database.sqlite3"
            first = DatabaseWriterLock(database, root / "locks")
            first.acquire()
            try:
                database.touch()
                contender = DatabaseWriterLock(database, root / "locks")
                with self.assertRaises(DatabaseWriterLockError):
                    contender.acquire()
                first.promote()
            finally:
                first.release()
            contender.acquire()
            contender.release()

    def test_promotion_blocks_hardlink_alias_by_shared_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "database.sqlite3"
            alias = root / "alias.sqlite3"
            first = DatabaseWriterLock(database, root / "locks")
            first.acquire()
            try:
                database.touch()
                os.link(database, alias)
                # Before promotion the alias has a distinct path lock and can
                # acquire; this proves the following failure is inode-based.
                before = DatabaseWriterLock(alias, root / "locks")
                before.acquire()
                before.release()
                first.promote()
                after = DatabaseWriterLock(alias, root / "locks")
                with self.assertRaises(DatabaseWriterLockError):
                    after.acquire()
            finally:
                first.release()
            after.acquire()
            after.release()

    def test_only_a_lock_held_elsewhere_counts_as_another_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            locks = root / "locks"
            self.assertFalse(database_safety.other_process_has_database(locks))
            # The files of a process that has ended stay behind.
            with DatabaseWriterLock(root / "ended.db", locks):
                pass
            with DatabaseWriterLock(root / "own.db", locks):
                self.assertFalse(database_safety.other_process_has_database(locks))
                unreadable = locks / "database-unreadable.lock"
                unreadable.write_bytes(b"{")
                with unreadable.open("r+b") as handle:
                    self.assertTrue(database_safety._try_lock(handle.fileno()))
                    self.assertTrue(database_safety.other_process_has_database(locks))
                    database_safety._unlock(handle.fileno())
                self.assertFalse(database_safety.other_process_has_database(locks))


@unittest.skipUnless(os.name == "posix", "Windows runs the same scenarios natively")
class WindowsDatabaseWriterLockTests(DatabaseWriterLockTests):
    """The same results through msvcrt's interface, backed here by POSIX locks."""

    def setUp(self):
        import fcntl

        locked = {}

        def locking(descriptor, mode, size):
            region = os.lseek(descriptor, 0, os.SEEK_CUR), size
            if mode == "unlock":
                self.assertEqual(locked.pop(descriptor), region)
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                return
            self.assertGreater(region[0], os.fstat(descriptor).st_size)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise PermissionError(errno.EACCES, "Permission denied") from error
            locked[descriptor] = region

        self.enterContext(patch.object(database_safety, "fcntl", None))
        self.enterContext(patch.object(database_safety, "msvcrt", SimpleNamespace(
            locking=locking, LK_NBLCK="lock", LK_UNLCK="unlock",
        )))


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

            connections = []
            connect, link = sqlite3.connect, os.link

            def open_connection(*arguments, **options):
                connections.append(connect(*arguments, **options))
                return connections[-1]

            def publish(*paths):
                # Windows neither links nor deletes a file that a connection still holds.
                for connection in connections:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        connection.execute("SELECT 1")
                link(*paths)

            with (
                patch.object(database_safety.sqlite3, "connect", open_connection),
                patch.object(database_safety.os, "link", publish),
            ):
                result = create_verified_database_backup_canonical(source, destination)

            self.assertEqual(4, len(connections))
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

    @unittest.skipUnless(sys.platform == "linux", "Linux no-replace rename")
    def test_backup_is_published_on_a_drive_without_hard_links(self):
        with tempfile.TemporaryDirectory() as directory:
            source, destination = (Path(directory) / name for name in ("source.sqlite3", "copy.sqlite3"))
            with closing(sqlite3.connect(source)) as connection:
                connection.execute("CREATE TABLE facts (value TEXT)")
            with patch("os.link", side_effect=OSError(errno.EPERM, "no hardlinks")):
                create_verified_database_backup_canonical(source, destination)
            self.assertEqual({source, destination}, set(Path(directory).iterdir()))

    def test_existing_destination_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            destination = root / "preview.sqlite3"
            source.touch()
            destination.write_text("keep", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "already exists"):
                create_verified_database_backup_canonical(source, destination)
            self.assertEqual("keep", destination.read_text(encoding="utf-8"))
