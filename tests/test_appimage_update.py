"""When an AppImage may be replaced, and how a verified download takes its place."""
import errno
import os
import stat
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("An AppImage runs only on Linux")

from adapters.updates.appimage import AppImage, AppImageInstaller, is_replaceable
from adapters.updates.releases import GitHubReleases
from application.updates import UpdateCancelled, UpdateError, UpdateFailure, Version
from tests.release_server import ReleaseServer

NEWER = Version(1, 3, 0)
OLD, NEW = b"old program", b"new program" * 1000


class AppImageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # The parents of the temporary directory belong to the machine that runs the tests.
        self.enterContext(patch("adapters.updates.appimage.Path.parents", property(
            lambda path: [parent for parent in _parents(path) if parent.is_relative_to(self.root)],
        )))
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o755)
        self.path = self.root / "Програми" / "Utility Tracker.AppImage"
        self.path.parent.mkdir(mode=0o755)
        self.path.write_bytes(OLD)
        self.path.chmod(0o755)

    def groups(self, *, name="user", members=(), others=()):
        """Describe the group of the files, which on this machine may have other members."""
        info = self.path.stat()
        user = SimpleNamespace(pw_uid=info.st_uid, pw_gid=info.st_gid, pw_name="user")
        return patch.multiple(
            "adapters.updates.appimage", pwd=SimpleNamespace(
                getpwuid=lambda _uid: user, getpwall=lambda: [user, *others], struct_passwd=object,
            ), grp=SimpleNamespace(getgrgid=lambda _gid: SimpleNamespace(gr_name=name, gr_mem=list(members))),
        )


_parents = Path.parents.__get__


class ReplaceableTests(AppImageTests):
    def test_no_other_account_may_change_the_file_or_a_directory_above_it(self):
        folder = self.path.parent
        for path, mode, expected in (
            (folder, 0o755, True), (folder, 0o700, True), (folder, 0o775, True), (folder, 0o777, False),
            (folder, 0o1777, True), (folder, 0o1775, True), (folder, 0o555, os.getuid() == 0),
            (self.path, 0o775, True), (self.path, 0o757, False), (self.path, 0o1777, False),
            (self.root, 0o777, False), (self.root, 0o1777, True), (self.root, 0o775, True),
        ):
            with self.subTest(path=path.name, mode=oct(mode)), self.groups():
                before = stat.S_IMODE(path.stat().st_mode)
                path.chmod(mode)
                self.assertEqual(expected, is_replaceable(self.path))
                path.chmod(before)

    def test_group_that_is_not_private_or_has_an_access_list_may_not_write(self):
        folder = self.path.parent
        folder.chmod(0o775)
        other = SimpleNamespace(pw_uid=-5, pw_gid=folder.stat().st_gid, pw_name="other")
        for groups in (
            self.groups(name="staff"), self.groups(members=["user", "other"]), self.groups(others=[other]),
        ):
            with groups:
                self.assertFalse(is_replaceable(self.path))
        with self.groups(members=["user"]):
            self.assertTrue(is_replaceable(self.path))
            entries = ((1, 7, -1), (2, 7, 12345), (4, 5, -1), (16, 7, -1), (32, 5, -1))
            access_list = struct.pack("<I", 2) + b"".join(struct.pack("<HHi", *entry) for entry in entries)
            try:
                os.setxattr(folder, "system.posix_acl_access", access_list)
            except OSError as error:
                if error.errno != errno.ENOTSUP:
                    raise
                self.skipTest("The file system has no access lists")
            self.assertFalse(is_replaceable(self.path))

    def test_only_an_own_ordinary_file_is_replaced(self):
        link = self.root / "link.AppImage"
        link.symlink_to(self.path)
        self.assertTrue(is_replaceable(self.path))
        for path in (link, self.path.parent, self.root / "absent"):
            self.assertFalse(is_replaceable(path))
        with patch("adapters.updates.appimage.os.getuid", return_value=os.getuid() + 1), \
                patch("adapters.updates.appimage.pwd.getpwuid", return_value=SimpleNamespace(
                    pw_uid=os.getuid() + 1, pw_gid=0, pw_name="other")):
            self.assertFalse(is_replaceable(self.path))


class ReplacementTests(AppImageTests):
    def setUp(self):
        super().setUp()
        self.server = self.enterContext(ReleaseServer().running())
        self.server.publish("1.3.0", NEW)
        self.shown = []
        self.installer = self.installer_of(extracted=False)

    def installer_of(self, *, extracted):
        return AppImageInstaller(
            AppImage(self.path, extracted), GitHubReleases(self.server.releases, timeout=5),
        )

    def prepare(self, cancelled=lambda: False):
        self.installer.prepare(NEWER, progress=self.shown.append, cancelled=cancelled)

    def assert_untouched(self):
        self.assertEqual(OLD, self.path.read_bytes())
        self.assertEqual([self.path], list(self.path.parent.iterdir()))

    def test_file_that_differs_from_the_published_one_is_never_kept(self):
        for sent, changes, reason in (
            (NEW[:-1], {}, UpdateFailure.NETWORK), (NEW + b"x", {}, UpdateFailure.DAMAGED),
            (NEW[:-1] + b"x", {}, UpdateFailure.DAMAGED), (b"", {}, UpdateFailure.NETWORK),
            (None, {"digest": "sha256:" + "0" * 64}, UpdateFailure.DAMAGED),
            (None, {"digest": None}, UpdateFailure.UNEXPECTED), (None, {"name": "other"}, UpdateFailure.UNEXPECTED),
            (None, {"browser_download_url": f"{self.server.address}/files/9.9.9"}, UpdateFailure.UNEXPECTED),
        ):
            with self.subTest(changes=changes, sent=sent and len(sent)), self.assertRaises(UpdateError) as raised:
                self.server.sent, self.server.changes = sent, changes
                self.prepare()
            self.assertEqual(reason, raised.exception.reason)
            self.assert_untouched()

    def test_full_disk_and_a_lost_right_are_named_and_leave_no_file(self):
        with patch("adapters.updates.appimage.os.fsync", side_effect=OSError(errno.ENOSPC, "full")), \
                self.assertRaises(UpdateError) as raised:
            self.prepare()
        self.assertEqual(UpdateFailure.STORAGE, raised.exception.reason)
        self.assert_untouched()
        self.path.parent.chmod(0o777)
        with self.assertRaises(UpdateError) as raised:
            self.prepare()
        self.assertEqual(UpdateFailure.NOT_REPLACEABLE, raised.exception.reason)
        self.assert_untouched()

    def test_cancelled_download_leaves_no_file(self):
        # The second half is sent, and the download cancelled, once the first one is reported.
        self.server.answer.clear()
        with self.assertRaises(UpdateCancelled):
            self.installer.prepare(
                NEWER, progress=lambda _percent: self.server.answer.set(), cancelled=self.server.answer.is_set,
            )
        self.assert_untouched()
        with self.assertRaises(UpdateCancelled):
            self.prepare(cancelled=lambda: True)
        self.assert_untouched()

    def test_prepared_file_takes_the_place_and_the_rights_of_the_old_one(self):
        events = []
        for extracted, options, old_mode, mode in (
            (False, [], 0o750, 0o750), (True, ["--appimage-extract-and-run"], 0o775, 0o755),
        ):
            with self.subTest(extracted=extracted), self.groups():
                self.path.write_bytes(OLD)
                self.path.chmod(old_mode)
                self.installer = self.installer_of(extracted=extracted)
                self.prepare()
                private, = set(self.path.parent.iterdir()) - {self.path}
                self.assertEqual(0o600, stat.S_IMODE(private.stat().st_mode))
                self.assertEqual(OLD, self.path.read_bytes())
                with patch("adapters.updates.appimage.subprocess.Popen", side_effect=events.append):
                    self.installer.apply(["--database", "a b"], replaced=lambda: events.append(self.path.read_bytes()))
                self.assertEqual([NEW, [str(self.path), *options, "--database", "a b"]], events)
                events.clear()
                self.assertEqual([self.path], list(self.path.parent.iterdir()))
                self.assertEqual(mode, stat.S_IMODE(self.path.stat().st_mode))
                self.installer.discard()
                self.assertEqual(NEW, self.path.read_bytes())
        self.assertEqual(100, self.shown[-1])

    def test_replacement_that_fails_keeps_the_old_file_and_starts_nothing(self):
        def lose_right():
            self.path.parent.chmod(0o777)

        def private():
            path, = self.path.parent.glob(".*")
            return path

        def lose_file():
            private().unlink()

        def change_file():
            private().write_bytes(NEW[:-1] + b"x")

        def extend_file():
            private().write_bytes(NEW + b"x")

        def refuse():
            self.enterContext(patch("adapters.updates.appimage.os.replace", side_effect=PermissionError))

        for change, reason in (
            (lose_right, UpdateFailure.NOT_REPLACEABLE), (lose_file, UpdateFailure.NOT_REPLACED),
            (change_file, UpdateFailure.NOT_REPLACED), (extend_file, UpdateFailure.NOT_REPLACED),
            (refuse, UpdateFailure.NOT_REPLACED),
        ):
            with self.subTest(change=change.__name__), \
                    patch("adapters.updates.appimage.subprocess.Popen", side_effect=self.fail):
                self.path.parent.chmod(0o755)
                self.prepare()
                change()
                with self.assertRaises(UpdateError) as raised:
                    self.installer.apply([], replaced=self.fail)
                self.assertEqual(reason, raised.exception.reason)
                self.assert_untouched()

    def test_window_that_ends_keeps_the_prepared_file_of_another_one(self):
        other = self.installer_of(extracted=False)
        other.prepare(NEWER, progress=self.shown.append, cancelled=lambda: False)
        self.prepare()
        other.discard()
        with patch("adapters.updates.appimage.subprocess.Popen"):
            self.installer.apply([], replaced=lambda: None)
        self.assertEqual(NEW, self.path.read_bytes())

    def test_applied_update_removes_what_ended_processes_left_before_another_one_starts(self):
        left = self.path.parent / ".UtilityTracker-ended.part"
        left.write_bytes(b"half")
        # It cannot be removed like a file.
        stuck = self.path.parent / ".UtilityTracker-stuck.part"
        stuck.mkdir()
        self.prepare()
        self.assertTrue(left.exists())

        def replaced():
            self.assertEqual({self.path, stuck}, set(self.path.parent.iterdir()))

        with patch("adapters.updates.appimage.subprocess.Popen") as start, \
                self.assertNoLogs("utilitytracker", "WARNING"):
            self.installer.apply([], replaced=replaced)
        start.assert_called_once_with([str(self.path)])

    def test_file_that_cannot_be_removed_does_not_stop_the_end_of_the_window(self):
        self.prepare()
        with patch("pathlib.Path.unlink", side_effect=PermissionError), \
                self.assertNoLogs("utilitytracker", "WARNING"):
            self.installer.discard()

    def test_new_program_that_does_not_start_is_told_apart(self):
        self.prepare()
        with patch("adapters.updates.appimage.subprocess.Popen", side_effect=OSError), \
                self.assertRaises(UpdateError) as raised:
            self.installer.apply([], replaced=lambda: None)
        self.assertEqual((UpdateFailure.NOT_STARTED, NEW), (raised.exception.reason, self.path.read_bytes()))

    def test_new_program_inherits_no_descriptor(self):
        self.server.publish("1.3.0", b"#!/bin/sh\nls /proc/self/fd > \"$1.part\"\nmv \"$1.part\" \"$1\"\n")
        self.prepare()
        result = self.root / "descriptors"
        started = []
        start = subprocess.Popen
        reading, writing = os.pipe()
        try:
            os.set_inheritable(writing, True)
            os.dup2(writing, 1023)
            with patch("adapters.updates.appimage.subprocess.Popen", side_effect=lambda command: started.append(start(command))):
                self.installer.apply([str(result)], replaced=lambda: None)
            started[0].wait(10)
        finally:
            for descriptor in (reading, writing, 1023):
                os.close(descriptor)
        # The listing itself has one more.
        self.assertLessEqual(set(result.read_text().split()), {"0", "1", "2", "3"})


if __name__ == "__main__":
    unittest.main()
