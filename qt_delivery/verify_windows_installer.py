"""Install, update and remove the packaged Windows program for the current account.

Runs on a disposable machine: it uses the real directories of the account, because the installer
ignores the environment. It refuses an account that has the program or its data already. The update
is made by the installer of the product, run from this checkout in a process of its own.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable
from functools import partial
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from adapters.sqlite_backups import SQLiteBackups
from adapters.updates.windows import (
    FEED_NAME,
    PACKAGE_ID,
    UPDATER_NAME,
    WindowsInstaller,
    open_manager,
    package_name,
)
from application.backups import OtherProcessError
from application.updates import (
    Release,
    ReleaseAsset,
    UpdateError,
    Version,
    parse_version,
)
from paths import user_data_dir, user_state_dir

from .build_windows_installer import (
    INSTALLER_NAME,
    TITLE,
    newer_version,
    program_version,
)
from .package_common import MANIFEST_NAME, NAME
from .verify_notices import notice_problems
from .windows_probe import PackagedProbe, run_lock_probe

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 180.0
APPLIED = "APPLIED"
OTHER_WINDOW = "OTHER_WINDOW"
REFUSED = "REFUSED"
MARKER = b"data of the user\n"
PRIVATE_FILES = ".UtilityTracker-*.part"


class InstallerCheckError(RuntimeError):
    pass


def _require(condition: bool, problem: str) -> None:
    if not condition:
        raise InstallerCheckError(problem)


def _wait(condition: Callable[[], bool], problem: str) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not condition():
        _require(time.monotonic() < deadline, f"timed out: {problem}")
        time.sleep(0.2)


# The update, in a process of its own: the updater waits for the end of the process that starts it


class _LocalReleases:
    """The files of one directory in the place of a published release."""

    def __init__(self, directory: Path):
        self._directory = directory

    def latest(self) -> Version | None:
        raise NotImplementedError

    def release(self, version: Version) -> Release:
        return Release(version, tuple(
            ReleaseAsset(path.name, path.stat().st_size, sha256(path.read_bytes()).hexdigest(), path.as_uri())
            for path in self._directory.iterdir()
        ))


def packaged_updater(package: Path) -> bytes:
    with ZipFile(package) as archive:
        return archive.read("lib/app/Squirrel.exe")


def shared_files(root: Path, version: Version) -> dict[Path, bytes]:
    """Read what every window uses: the updater and the package under its published name."""
    return _content([root / UPDATER_NAME, root / "packages" / package_name(version)])


def private_files(root: Path) -> set[Path]:
    return {path for directory in (root, root / "packages") for path in directory.glob(PRIVATE_FILES)}


def _update(root: Path, newer: Path, version: Version, arguments: list[str], *, damage: bool) -> str:
    """Prepare and apply an update as the program does, and return what became of it."""
    from velopack import VelopackLocatorConfig

    locator = VelopackLocatorConfig(
        root, root / UPDATER_NAME, root / "packages", root / "current" / "sq.version", root / "current", False,
    )
    # Another window of the program has prepared the same version and ends first.
    other, installer = (
        WindowsInstaller(root, _LocalReleases(newer), partial(open_manager, locator=locator)) for _window in range(2)
    )
    before = private_files(root)
    shared = shared_files(root, version)
    other.prepare(version, progress=lambda _percent: None, cancelled=lambda: False)
    others = private_files(root)
    installer.prepare(version, progress=lambda _percent: None, cancelled=lambda: False)
    private, = private_files(root) - others
    other.discard()
    _require(private_files(root) == before | {private}, "the end of a window did not remove only its own package")
    _require(private.read_bytes() == (newer / package_name(version)).read_bytes(), "the prepared package differs")
    _require(shared_files(root, version) == shared, "the preparation changed the files of all windows")
    if damage:
        with private.open("ab") as stream:
            stream.write(b"changed")
    try:
        with SQLiteBackups().sole_process() as guard:
            installer.apply(arguments, replaced=guard.release)
    except OtherProcessError:
        return OTHER_WINDOW
    except UpdateError:
        return REFUSED
    finally:
        installer.discard()
    return APPLIED


# The installation as the user sees it


class _Installation:
    def __init__(self, dist: Path, newer: Path):
        local, roaming = Path(os.environ["LOCALAPPDATA"]), Path(os.environ["APPDATA"])
        self.root = local / PACKAGE_ID
        self.program = self.root / "current"
        self.executable = self.program / f"{NAME}.exe"
        self.updater = self.root / UPDATER_NAME
        self.shortcuts = (
            Path(os.environ["USERPROFILE"]) / "Desktop" / f"{TITLE}.lnk",
            roaming / "Microsoft/Windows/Start Menu/Programs" / f"{TITLE}.lnk",
        )
        self.portable = dist / NAME
        self.setup = dist / INSTALLER_NAME
        self.newer = newer
        self.version = program_version(self.portable)
        self.newer_version = newer_version(self.portable)

    def probe(self, executable: Path, expected: str) -> None:
        with PackagedProbe(executable, os.environ, "--update-probe") as probe:
            probe.require_success()
            if probe.result() != expected:
                raise probe.failure(f"did not report {expected.strip()!r}")

    def install(self) -> None:
        subprocess.run([str(self.setup), "--silent"], check=True, timeout=TIMEOUT)
        _wait(self.executable.is_file, "the program is installed")
        for shortcut in self.shortcuts:
            _require(shortcut.is_file(), f"a shortcut is missing: {ascii(str(shortcut))}")

    def check_files(self) -> None:
        notices = self.program / "licenses"
        lines = (notices / MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
        _require(bool(lines), "the file manifest is empty")
        for line in lines:
            digest, name = line.split("  ", 1)
            path = self.program / name
            _require(
                path.is_file() and sha256(path.read_bytes()).hexdigest() == digest, f"an installed file differs: {name}",
            )
        _count, problems = notice_problems(Path(sysconfig.get_path("purelib")), notices, appimage=False)
        _require(not problems, f"notices of the installed program: {problems}")

    def spoil(self) -> set[Path]:
        """Leave what an interrupted update could, which an applied one repairs; return its private files."""
        (self.root / "packages" / package_name(self.newer_version)).write_bytes(b"wrong package")
        content = self.updater.read_bytes()
        self.updater.write_bytes(content[: len(content) // 2])
        left = {directory / PRIVATE_FILES.replace("*", "ended") for directory in (self.root, self.root / "packages")}
        for path in left:
            path.write_bytes(b"half")
        return left

    def update(self, *arguments: str, damage: bool = False) -> str:
        command = [
            sys.executable, "-m", "qt_delivery.verify_windows_installer", "--newer", str(self.newer),
            "--update", str(self.root), str(self.newer_version), *(["--damage"] if damage else []), "--", *arguments,
        ]
        completed = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True, timeout=TIMEOUT)
        return completed.stdout.splitlines()[-1]

    def refuse(self, expected: str, *, damage: bool = False) -> None:
        left = self.spoil()
        shared = shared_files(self.root, self.newer_version)
        with tempfile.TemporaryDirectory() as directory:
            result = Path(directory) / "result.txt"
            outcome = self.update("--update-probe", "--probe-result", str(result), damage=damage)
            _require(outcome == expected, f"the update was not refused as {expected}: {outcome}")
            # A started updater would have replaced the program and started it by now.
            time.sleep(10)
            _require(not result.exists(), "the refused update started the program")
        _require(program_version(self.program) == self.version, "the refused update replaced the program")
        _require(shared_files(self.root, self.newer_version) == shared, "the refused update changed shared files")
        _require(private_files(self.root) == left, "the refused update did not remove only its own files")

    def apply(self) -> None:
        self.spoil()
        with tempfile.TemporaryDirectory(prefix="probe of ") as directory:
            result = Path(directory) / "restart result.txt"
            outcome = self.update("--update-probe", "--probe-result", str(result))
            _require(outcome == APPLIED, f"the update was not applied: {outcome}")
            _wait(result.is_file, "the updated program starts with the given arguments")
            text = result.read_text(encoding="utf-8")
            _require(text == f"UPDATE_READY version={self.newer_version} update=install\n", f"it reported {text!r}")
        _require(program_version(self.program) == self.newer_version, "another version is installed")
        _require(
            self.updater.read_bytes() == packaged_updater(self.newer / package_name(self.newer_version)),
            "the updater is not that of the installed package",
        )
        _require(not private_files(self.root), "the update left private files")

    def remove(self) -> None:
        subprocess.run([str(self.updater), "--uninstall", "--silent"], check=True, timeout=TIMEOUT)
        _wait(lambda: not self.program.exists(), "the program is removed")
        for shortcut in self.shortcuts:
            _require(not shortcut.exists(), f"a shortcut stayed: {ascii(str(shortcut))}")

    def wait_removed(self) -> None:
        """Wait for the command that Windows runs after the end of the updater: it removes the updater too."""
        try:
            _wait(lambda: not self.root.exists(), "the installation directory is removed")
        except InstallerCheckError as error:
            left = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
            raise InstallerCheckError(f"the removal left the installation directory with {ascii(left)}") from error


def _content(paths: list[Path]) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in paths}


def verify(dist: Path, newer: Path) -> None:
    installation = _Installation(dist, newer)
    data, state = Path(user_data_dir()), Path(user_state_dir())
    for path in (installation.root, data, state):
        _require(not path.exists(), f"this account already has {ascii(str(path))}; use a disposable machine")

    def done(step: str) -> None:
        print(f"passed: {step}", flush=True)

    markers = [data / "marker.txt", state / "marker.txt"]
    for marker in markers:
        marker.parent.mkdir(parents=True)
        marker.write_bytes(MARKER)
    shown = installation.version or "none"
    portable = installation.portable / f"{NAME}.exe"
    installation.probe(portable, f"UPDATE_READY version={shown} update=download\n")
    database = run_lock_probe(portable, os.environ)
    _require(database.is_relative_to(data.resolve()), "the portable program opened another database")
    done("the portable program offers a download and has the working database")

    installation.install()
    installation.check_files()
    installation.probe(installation.executable, f"UPDATE_READY version={shown} update=install\n")
    _require(run_lock_probe(installation.executable, os.environ) == database, "the installed program has another database")
    done("the installer adds the program, both shortcuts and the notices")

    with PackagedProbe(installation.executable, os.environ, "--lock-probe", "300") as window:
        window.wait_database()
        installation.refuse(OTHER_WINDOW)
        _require(not window.has_ended(), "the update ended another window")
    done("another window prevents the update and stays open")

    installation.refuse(REFUSED, damage=True)
    done("a package changed after its preparation is not installed")

    # Every opening of a database counts in its header, so the last one must be over.
    kept = _content([*markers, database])
    _require(all(kept[marker] == MARKER for marker in markers), "the installation changed the data of the user")
    installation.apply()
    _require(_content(list(kept)) == kept, "the update changed the data of the user")
    done("the update replaces the program and starts it with the given arguments")

    installation.remove()
    _require(_content(list(kept)) == kept, "the removal changed the data of the user")
    done("the removal deletes the program and both shortcuts and keeps the data of the user")
    installation.wait_removed()
    done("nothing stays in the installation directory")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m qt_delivery.verify_windows_installer", description=__doc__)
    parser.add_argument(
        "--newer", type=Path, required=True, metavar="DIRECTORY", help="the output of build_windows_installer --newer",
    )
    parser.add_argument("--update", nargs=2, metavar=("ROOT", "VERSION"), help=argparse.SUPPRESS)
    parser.add_argument("--damage", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("arguments", nargs="*", help=argparse.SUPPRESS)
    options = parser.parse_args()
    newer = options.newer.resolve()
    if options.update is None:
        verify(ROOT / "dist", newer)
        return
    root, version = Path(options.update[0]), parse_version(options.update[1])
    _require(version is not None and (newer / FEED_NAME).is_file(), "the update is not described")
    assert version is not None
    print(_update(root, newer, version, options.arguments, damage=options.damage))


if __name__ == "__main__":
    main()
