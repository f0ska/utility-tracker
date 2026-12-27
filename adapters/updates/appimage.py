"""The running AppImage: whether it may be replaced, and its replacement by a newer one."""

import errno
import grp
import os
import pwd
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from application.updates import (
    ReleaseAsset,
    ReleaseReader,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
    Version,
)
from paths import is_packaged

from .downloads import (
    create_private_file,
    download,
    is_published,
    remove_file,
    remove_private_files,
)

ASSET_NAME = "UtilityTracker-x86_64.AppImage"
EXTRACT_AND_RUN = "--appimage-extract-and-run"
_ACCESS_LIST = "system.posix_acl_access"


@dataclass(frozen=True)
class AppImage:
    path: Path
    # Started without a mount: its runtime unpacked it into an ordinary directory.
    extracted: bool

    @property
    def command(self) -> list[str]:
        """The command that starts it the same way; the runtime reads only the first option."""
        return [str(self.path), *([EXTRACT_AND_RUN] if self.extracted else [])]


def running_appimage() -> AppImage | None:
    """Find the AppImage this process runs from.

    A program unpacked inside the environment of another AppImage must not take that one for its own.
    """
    path, directory = os.environ.get("APPIMAGE"), os.environ.get("APPDIR")
    if not is_packaged() or not path or not directory:
        return None
    if not Path(sys.executable).resolve().is_relative_to(Path(directory).resolve()):
        return None
    return AppImage(Path(path), extracted=not os.path.ismount(directory))


def _has_access_list(path: Path) -> bool:
    try:
        os.getxattr(path, _ACCESS_LIST)
    except OSError as error:
        return error.errno not in (errno.ENODATA, errno.ENOTSUP)
    return True


def _is_private_group(group: int, user: pwd.struct_passwd) -> bool:
    """Whether the group is the one that some systems create for each user, without other members."""
    entry = grp.getgrgid(group)
    return (
        group == user.pw_gid and entry.gr_name == user.pw_name
        and all(member == user.pw_name for member in entry.gr_mem)
        and all(other.pw_uid == user.pw_uid for other in pwd.getpwall() if other.pw_gid == group)
    )


def _only_user_changes(path: Path, user: pwd.struct_passwd) -> bool:
    """Whether no other account except root can change the file, or replace a file in the directory."""
    info = path.lstat()
    if info.st_uid not in (user.pw_uid, 0):
        return False
    if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX:
        return True
    if info.st_mode & stat.S_IWOTH:
        return False
    return not info.st_mode & stat.S_IWGRP or (
        _is_private_group(info.st_gid, user) and not _has_access_list(path)
    )


def is_replaceable(path: Path) -> bool:
    """Whether this user can replace the file and no other account can do so."""
    try:
        user = pwd.getpwuid(os.getuid())
        info = path.lstat()
        return (
            path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_uid == user.pw_uid
            and os.access(path.parent, os.W_OK | os.X_OK)
            and all(_only_user_changes(item, user) for item in (path, *path.parents))
        )
    except (OSError, KeyError):
        return False


class AppImageInstaller:
    """Download the new AppImage beside the running one and put it in its place."""

    def __init__(self, image: AppImage, releases: ReleaseReader):
        self._image = image
        self._releases = releases
        self._private: tuple[Path, ReleaseAsset] | None = None
        # The window can close, and discard the file, while another thread creates it.
        self._lock = Lock()

    def prepare(
        self, version: Version, *, progress: Callable[[int], None], cancelled: Callable[[], bool],
    ) -> None:
        asset = self._releases.release(version).asset(ASSET_NAME)
        if not is_replaceable(self._image.path):
            raise UpdateError(UpdateFailure.NOT_REPLACEABLE)
        try:
            with os.fdopen(self._create(asset, cancelled), "wb") as target:
                download(asset, target, progress=progress, cancelled=cancelled)
                target.flush()
                os.fsync(target.fileno())
        except OSError as error:
            self.discard()
            raise UpdateError(UpdateFailure.STORAGE) from error
        except BaseException:
            self.discard()
            raise

    def _create(self, asset: ReleaseAsset, cancelled: Callable[[], bool]) -> int:
        with self._lock:
            if cancelled():
                raise UpdateCancelled
            descriptor, private = create_private_file(self._image.path.parent)
            self._private = private, asset
            return descriptor

    def apply(self, arguments: Sequence[str], *, replaced: Callable[[], None]) -> None:
        try:
            self._replace()
        except OSError as error:
            self.discard()
            raise UpdateError(UpdateFailure.NOT_REPLACED) from error
        except BaseException:
            self.discard()
            raise
        self._private = None
        # The caller has excluded every other process with an update of its own until this call.
        remove_private_files(self._image.path.parent)
        replaced()
        try:
            # A new process: it inherits no descriptor of the mount, which goes away with this one.
            subprocess.Popen([*self._image.command, *arguments])
        except OSError as error:
            raise UpdateError(UpdateFailure.NOT_STARTED) from error

    def _replace(self) -> None:
        path = self._image.path
        if self._private is None or not is_published(*self._private):
            raise UpdateError(UpdateFailure.NOT_REPLACED)
        if not is_replaceable(path):
            raise UpdateError(UpdateFailure.NOT_REPLACEABLE)
        private, _asset = self._private
        # The group of the new file can be another one than that of the old file.
        private.chmod(stat.S_IMODE(path.stat().st_mode) & ~(stat.S_IWGRP | stat.S_IWOTH))
        os.replace(private, path)

    def discard(self) -> None:
        with self._lock:
            private, self._private = self._private, None
            if private is not None:
                remove_file(private[0])
