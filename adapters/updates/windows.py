"""The program that the Windows installer placed, and its update by the updater beside it.

The installation directory holds the program in current, the updater Update.exe and the packages.
All windows share it, so the names in it are written only when an update is applied.
Velopack only finds it, reads the feed and starts the updater. Its own download is not used: that
one writes over the installed Update.exe, which a full disk would leave incomplete.
"""

import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import TYPE_CHECKING, BinaryIO
from zipfile import ZipFile

from application.updates import (
    ReleaseAsset,
    ReleaseReader,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
    Version,
)

from .downloads import (
    create_private_file,
    download,
    is_published,
    remove_file,
    remove_private_files,
)

if TYPE_CHECKING:
    from velopack import UpdateInfo, UpdateManager, VelopackLocatorConfig

PACKAGE_ID = "UtilityTrackerApp"
FEED_NAME = "releases.win.json"
UPDATER_NAME = "Update.exe"
# Its name inside a package; Velopack takes the first one too.
_PACKAGED_UPDATER = "Squirrel.exe"


def package_name(version: Version) -> str:
    return f"{PACKAGE_ID}-{version}-full.nupkg"


def open_manager(feed: Path, locator: "VelopackLocatorConfig | None" = None) -> "UpdateManager":
    """Describe an installation, by default the one of this process; raise RuntimeError without one."""
    # Only the Windows package contains it.
    import velopack

    return velopack.UpdateManager(str(feed), None, locator)


def running_installation() -> Path | None:
    """Return the directory this process is installed in; None for the portable program."""
    directory = Path(sys.executable).parent
    try:
        manager = open_manager(directory)
    except RuntimeError:
        return None
    return None if manager.get_is_portable() else directory.parent


@dataclass(frozen=True)
class _Prepared:
    # The package under its private name.
    path: Path
    asset: ReleaseAsset
    manager: "UpdateManager"
    update: "UpdateInfo"


class WindowsInstaller:
    """Put a verified package and its updater in their places, and let the updater install it."""

    def __init__(
        self, root: Path, releases: ReleaseReader, manager: Callable[[Path], "UpdateManager"] = open_manager,
    ):
        self._packages = root / "packages"
        self._updater = root / UPDATER_NAME
        self._releases = releases
        self._manager = manager
        self._private: list[tuple[Path, BinaryIO]] = []
        self._prepared: _Prepared | None = None
        # The window can close, and discard the files, while another thread creates them.
        self._lock = Lock()

    def prepare(
        self, version: Version, *, progress: Callable[[int], None], cancelled: Callable[[], bool],
    ) -> None:
        release = self._releases.release(version)
        asset = release.asset(package_name(version))
        feed = BytesIO()
        download(release.asset(FEED_NAME), feed, progress=lambda _percent: None, cancelled=cancelled)
        try:
            with self._lock:
                manager, update = self._read_feed(feed.getvalue(), version, asset)
                if cancelled():
                    raise UpdateCancelled
                self._packages.mkdir(exist_ok=True)
                package, target = self._create(self._packages)
            download(asset, target, progress=progress, cancelled=cancelled)
            with self._lock:
                if cancelled():
                    raise UpdateCancelled
                _finish(target)
                _packaged_updater(package)  # A package without it cannot be applied.
                self._prepared = _Prepared(package, asset, manager, update)
        except OSError as error:
            self.discard()
            raise UpdateError(UpdateFailure.STORAGE) from error
        except BaseException:
            self.discard()
            raise

    def _read_feed(self, content: bytes, version: Version, asset: ReleaseAsset) -> "tuple[UpdateManager, UpdateInfo]":
        """Take the description of the package that the updater needs; it must name exactly this one."""
        with TemporaryDirectory(prefix="UtilityTracker-") as directory:
            (Path(directory) / FEED_NAME).write_bytes(content)
            try:
                manager = self._manager(Path(directory))
                update = manager.check_for_updates()
            except RuntimeError as error:
                raise UpdateError(UpdateFailure.UNEXPECTED) from error
        if update is not None:
            found = update.TargetFullRelease
            if (found.PackageId, found.Version, found.FileName, found.Size, found.SHA256.lower()) == (
                PACKAGE_ID, str(version), asset.name, asset.size, asset.sha256,
            ):
                return manager, update
        raise UpdateError(UpdateFailure.UNEXPECTED)

    def _create(self, directory: Path) -> tuple[Path, BinaryIO]:
        descriptor, path = create_private_file(directory)
        private = path, os.fdopen(descriptor, "wb")
        self._private.append(private)
        return private

    def apply(self, arguments: Sequence[str], *, replaced: Callable[[], None]) -> None:
        # The updater ends every process of the program, so no other one may start before this one ends.
        del replaced
        placed = None
        try:
            prepared = self._prepared
            if prepared is None or not is_published(prepared.path, prepared.asset):
                raise UpdateError(UpdateFailure.NOT_REPLACED)
            updater, target = self._create(self._updater.parent)
            target.write(_packaged_updater(prepared.path))
            _finish(target)
            # Each file gets its name in one step: the installed updater is always complete.
            package = self._packages / prepared.asset.name
            os.replace(prepared.path, package)
            placed = package
            os.replace(updater, self._updater)
            # The caller has excluded every other process with an update of its own.
            for directory in (self._packages, self._updater.parent):
                remove_private_files(directory)
            prepared.manager.wait_exit_then_apply_updates(
                prepared.update, silent=False, restart=True, restart_args=list(arguments),
            )
        except BaseException as error:
            self.discard()
            if placed is not None:
                remove_file(placed)
            if isinstance(error, (OSError, RuntimeError)):
                raise UpdateError(UpdateFailure.NOT_REPLACED) from error
            raise
        self._private.clear()
        self._prepared = None

    def discard(self) -> None:
        with self._lock:
            self._prepared = None
            for path, stream in self._private:
                try:
                    # Windows cannot remove an open file, and the thread that writes it may still wait for the network.
                    stream.close()
                except OSError:
                    pass  # The rest of the content did not fit.
                remove_file(path)
            self._private.clear()


def _packaged_updater(package: Path) -> bytes:
    with ZipFile(package) as archive:
        entry = next((name for name in archive.namelist() if name.endswith(_PACKAGED_UPDATER)), None)
        if entry is None:
            raise UpdateError(UpdateFailure.UNEXPECTED)
        return archive.read(entry)


def _finish(stream: BinaryIO) -> None:
    stream.flush()
    os.fsync(stream.fileno())
    stream.close()
