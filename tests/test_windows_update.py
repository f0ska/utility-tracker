"""How a verified package and its updater take their places in the Windows installation."""
import errno
import json
import os
import unittest
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from zipfile import ZipFile

from adapters.updates.windows import WindowsInstaller
from application.updates import (
    Release,
    ReleaseAsset,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
    Version,
)

NEWER = Version(1, 3, 0)
PACKAGE = "UtilityTrackerApp-1.3.0-full.nupkg"
OLD, NEW = b"old updater" * 100, b"new updater" * 1000


class FileReleases:
    """A published release whose files are in a directory."""

    def __init__(self, directory: Path):
        self.directory = directory

    def latest(self) -> Version | None:
        raise AssertionError("The installation reads only the shown version")

    def release(self, version: Version) -> Release:
        return Release(version, tuple(
            ReleaseAsset(path.name, path.stat().st_size, sha256(path.read_bytes()).hexdigest(), path.as_uri())
            for path in self.directory.iterdir()
        ))


class FakeManager:
    """Reads the feed like Velopack and records the start of the updater."""

    def __init__(self, directory: Path):
        found = json.loads((directory / "releases.win.json").read_text(encoding="utf-8"))["Assets"]
        self.update = SimpleNamespace(TargetFullRelease=SimpleNamespace(**found[0])) if found else None
        self.started: list[list[str]] = []
        self.failure: RuntimeError | None = None
        self.starting: Callable[[], None] = lambda: None

    def get_is_portable(self):
        return False

    def check_for_updates(self):
        return self.update

    def wait_exit_then_apply_updates(self, update, silent=False, restart=True, restart_args=None):
        if self.failure is not None:
            raise self.failure
        assert update is self.update and not silent and restart
        self.starting()
        self.started.append(list(restart_args or ()))


class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "Програми" / "UtilityTrackerApp"
        self.packages = self.root / "packages"
        self.packages.mkdir(parents=True)
        self.updater = self.root / "Update.exe"
        self.updater.write_bytes(OLD)
        self.published = Path(temporary.name) / "published"
        self.published.mkdir()
        self.publish()
        self.managers: list[FakeManager] = []
        self.installer = WindowsInstaller(self.root, FileReleases(self.published), self.open_manager)

    def open_manager(self, feed: Path) -> Any:
        manager = FakeManager(feed)
        self.managers.append(manager)
        return manager

    def publish(self, **changes):
        package = self.published / PACKAGE
        with ZipFile(package, "w") as archive:
            archive.writestr("lib/app/UtilityTracker.exe", b"program")
            archive.writestr("lib/app/Squirrel.exe", NEW)
            archive.writestr("other/Squirrel.exe", b"a later one")
        content = package.read_bytes()
        (self.published / "releases.win.json").write_text(json.dumps({"Assets": [{
            "PackageId": "UtilityTrackerApp", "Version": "1.3.0", "Type": "Full", "FileName": PACKAGE,
            "SHA256": sha256(content).hexdigest().upper(), "Size": len(content),
        } | changes]}), encoding="utf-8")

    def prepare(self, progress=lambda _percent: None, cancelled=lambda: False):
        self.installer.prepare(NEWER, progress=progress, cancelled=cancelled)

    def assert_untouched(self):
        self.assertEqual(OLD, self.updater.read_bytes())
        self.assertEqual({self.packages, self.updater}, set(self.root.iterdir()))
        self.assertEqual([], list(self.packages.iterdir()))

    def private_files(self) -> list[Path]:
        return [*self.packages.glob(".*"), *self.root.glob(".*")]

    def test_prepared_package_and_its_updater_take_their_places_only_when_applied(self):
        place = self.packages / PACKAGE
        place.write_bytes(b"wrong")
        self.updater.write_bytes(OLD[:7])
        # What ended processes left; the last one cannot be removed like a file.
        for directory in (self.packages, self.root):
            (directory / ".UtilityTracker-ended.part").write_bytes(b"half")
        stuck = self.packages / ".UtilityTracker-stuck.part"
        stuck.mkdir()
        self.prepare()
        self.assertEqual((b"wrong", OLD[:7]), (place.read_bytes(), self.updater.read_bytes()))
        self.assertEqual(4, len(self.private_files()))

        def started():
            self.assertEqual((self.published / PACKAGE).read_bytes(), place.read_bytes())
            self.assertEqual(NEW, self.updater.read_bytes())
            self.assertEqual([stuck], self.private_files())

        self.managers[-1].starting = started
        with self.assertNoLogs("utilitytracker", "WARNING"):
            self.installer.apply(["--database", "a b"], replaced=lambda: self.fail("The guard was released"))
        self.assertEqual([["--database", "a b"]], self.managers[-1].started)
        # The updater needs the package after this process has ended.
        self.installer.discard()
        self.assertTrue(place.exists())

    def test_window_that_ends_keeps_the_prepared_package_of_another_one(self):
        other = WindowsInstaller(self.root, FileReleases(self.published), self.open_manager)
        other.prepare(NEWER, progress=lambda _percent: None, cancelled=lambda: False)
        self.prepare()
        other.discard()
        self.installer.apply([], replaced=lambda: self.fail("The guard was released"))
        self.assertEqual([[]], self.managers[-1].started)

    def test_release_that_does_not_describe_its_package_changes_nothing(self):
        def lose(name):
            (self.published / name).unlink()

        for name, publish, reason in (
            ("other id", lambda: self.publish(PackageId="Other"), UpdateFailure.UNEXPECTED),
            ("other version", lambda: self.publish(Version="1.4.0"), UpdateFailure.UNEXPECTED),
            ("other file", lambda: self.publish(FileName="../x.nupkg"), UpdateFailure.UNEXPECTED),
            ("other size", lambda: self.publish(Size=1), UpdateFailure.UNEXPECTED),
            ("other content", lambda: self.publish(SHA256="0" * 64), UpdateFailure.UNEXPECTED),
            ("no feed", lambda: lose("releases.win.json"), UpdateFailure.UNEXPECTED),
            ("no package", lambda: lose(PACKAGE), UpdateFailure.UNEXPECTED),
        ):
            with self.subTest(name):
                self.publish()
                publish()
                with self.assertRaises(UpdateError) as raised:
                    self.prepare()
                self.assertEqual(reason, raised.exception.reason)
                self.assert_untouched()

    def test_package_without_an_updater_is_a_failure(self):
        with ZipFile(self.published / PACKAGE, "w") as archive:
            archive.writestr("lib/app/UtilityTracker.exe", b"program")
        content = (self.published / PACKAGE).read_bytes()
        feed = self.published / "releases.win.json"
        described = json.loads(feed.read_text(encoding="utf-8"))
        described["Assets"][0] |= {"Size": len(content), "SHA256": sha256(content).hexdigest()}
        feed.write_text(json.dumps(described), encoding="utf-8")
        with self.assertRaises(UpdateError) as raised:
            self.prepare()
        self.assertEqual(UpdateFailure.UNEXPECTED, raised.exception.reason)
        self.assert_untouched()

    def test_installed_updater_is_complete_at_every_step_and_after_every_failure(self):
        """Fail each write and each replacement in turn, as a full disk or a locked file does."""
        for operation, failing, reason in (
            ("fsync", 1, UpdateFailure.STORAGE), ("fsync", 2, UpdateFailure.NOT_REPLACED),
            ("replace", 1, UpdateFailure.NOT_REPLACED), ("replace", 2, UpdateFailure.NOT_REPLACED),
        ):
            calls, real = [], getattr(os, operation)

            def fail(*arguments, calls=calls, failing=failing, real=real):
                calls.append(arguments)
                self.assertEqual(OLD, self.updater.read_bytes())
                if len(calls) == failing:
                    raise OSError(errno.ENOSPC, "No space left")
                return real(*arguments)

            with self.subTest(operation=operation, failing=failing), \
                    patch(f"adapters.updates.windows.os.{operation}", side_effect=fail), \
                    self.assertRaises(UpdateError) as raised:
                self.prepare()
                self.installer.apply([], replaced=lambda: self.fail("The guard was released"))
            self.assertEqual((reason, failing), (raised.exception.reason, len(calls)))
            self.assertEqual([], self.managers[-1].started)
            self.assert_untouched()

    def test_closed_window_removes_the_files_of_a_download_and_of_a_prepared_update(self):
        closed = []

        def close(_percent):
            self.assertEqual(1, len(list(self.packages.iterdir())))
            closed.append(True)
            # Windows removes the file only after it is closed, while the thread still writes it.
            self.installer.discard()
            self.assertEqual([], list(self.packages.iterdir()))

        with self.assertRaises((UpdateCancelled, UpdateError)):
            self.prepare(progress=close, cancelled=lambda: bool(closed))
        self.assert_untouched()
        self.prepare()
        self.installer.discard()
        self.assert_untouched()

    def test_changed_or_missing_package_and_an_updater_that_does_not_start_apply_nothing(self):
        def refuse(_package):
            self.managers[-1].failure = RuntimeError("The updater is blocked")

        for name, change, updater in (
            ("changed", lambda package: package.write_bytes(package.read_bytes()[:-1] + b"x"), OLD),
            ("longer", lambda package: package.write_bytes(package.read_bytes() + b"x"), OLD),
            ("missing", Path.unlink, OLD), ("blocked", refuse, NEW),
        ):
            with self.subTest(name):
                self.prepare()
                package, = self.private_files()
                change(package)
                with self.assertRaises(UpdateError) as raised:
                    self.installer.apply([], replaced=lambda: self.fail("The guard was released"))
                self.assertEqual(UpdateFailure.NOT_REPLACED, raised.exception.reason)
                self.assertEqual([], self.managers[-1].started)
                self.assertEqual(updater, self.updater.read_bytes())
                self.assertEqual([], list(self.packages.iterdir()))
                self.assertEqual([], self.private_files())


if __name__ == "__main__":
    unittest.main()
