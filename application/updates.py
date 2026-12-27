"""Versions of the program: which build runs, when it asks for a newer one and what it offers."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import NamedTuple, Protocol

RELEASE_PAGE = "https://github.com/f0ska/utility-tracker/releases/latest"
CHECK_INTERVAL = timedelta(hours=24)

_NUMBER = "(0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}")


class Version(NamedTuple):
    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def parse_version(text: str) -> Version | None:
    """Read an exact X.Y.Z, or return None for any other form."""
    match = _VERSION.fullmatch(text)
    return Version(*map(int, match.groups())) if match else None


def parse_release_tag(tag: str) -> Version | None:
    """Read an exact vX.Y.Z, or return None: other tags are not releases."""
    return parse_version(tag[1:]) if tag.startswith("v") else None


@dataclass(frozen=True)
class Build:
    """The running program: a source launch, or a package that may have no version."""

    packaged: bool
    version: Version | None
    # Placed by the Windows installer, which can also put the program back when an update breaks it.
    installed: bool = False

    @property
    def checks_updates(self) -> bool:
        return self.packaged and self.version is not None


class UpdateFailure(Enum):
    NETWORK = "network"
    SERVICE_BUSY = "service-busy"
    UNEXPECTED = "unexpected"
    # Before the restart
    WITHDRAWN = "withdrawn"
    DAMAGED = "damaged"
    STORAGE = "storage"
    OTHER_WINDOWS = "other-windows"
    BACKUPS_BUSY = "backups-busy"
    COPY_FAILED = "copy-failed"
    # At the replacement of the program as well
    NOT_REPLACEABLE = "not-replaceable"
    NOT_REPLACED = "not-replaced"
    # The program is replaced already.
    NOT_STARTED = "not-started"


class UpdateError(Exception):
    def __init__(self, reason: UpdateFailure):
        super().__init__(reason.value)
        self.reason = reason


class UpdateCancelled(Exception):
    """The window closed while an update was prepared."""


@dataclass(frozen=True)
class ReleaseAsset:
    """A file of a release; one is accepted only with this size and SHA-256."""

    name: str
    size: int
    sha256: str
    address: str


@dataclass(frozen=True)
class Release:
    version: Version
    assets: tuple[ReleaseAsset, ...]

    def asset(self, name: str) -> ReleaseAsset:
        for asset in self.assets:
            if asset.name == name:
                return asset
        raise UpdateError(UpdateFailure.UNEXPECTED)


@dataclass(frozen=True)
class UpdateRecord:
    """What is kept between starts: when the last check began and what the last successful one found."""

    last_check: datetime | None = None
    found: Version | None = None


def latest_record(own: UpdateRecord, stored: UpdateRecord, now: datetime, *, own_written: bool) -> UpdateRecord:
    """Choose the last check of all running windows.

    A failed write leaves the stored record behind the own one. Otherwise the stored record of the
    same check is the later one: its result follows its start. A time that the clock has not reached
    says nothing about the order.
    """
    if own_written and stored.last_check == own.last_check:
        return stored
    latest = own
    for record in (own, stored):
        if record.last_check is None or record.last_check > now:
            continue
        if latest.last_check is None or latest.last_check > now or record.last_check > latest.last_check:
            latest = record
    return latest


def check_is_due(record: UpdateRecord, now: datetime) -> bool:
    if record.last_check is None:
        return True
    return not timedelta(0) <= now - record.last_check < CHECK_INTERVAL


def offered_version(build: Build, found: Version | None) -> Version | None:
    """Return the found version when it is newer than the running one."""
    if not build.checks_updates or build.version is None or found is None:
        return None
    return found if found > build.version else None


class InstallStage(Enum):
    DOWNLOADING = "downloading"
    PREPARED = "prepared"
    # The database is copied, and the program restarts after it.
    COPYING = "copying"


@dataclass(frozen=True)
class UpdateStatus:
    """What the windows show. A quiet check changes only the offer."""

    build: Build
    offer: Version | None = None
    # Whether the program can install the offer itself.
    installable: bool = False
    # The user's own check runs, found nothing newer, or failed.
    checking: bool = False
    up_to_date: bool = False
    failure: UpdateFailure | None = None
    # The installation of a version, which a later offer does not change; after a failure the failed one.
    stage: InstallStage | None = None
    installing: Version | None = None
    progress: int = 0
    install_failure: UpdateFailure | None = None


class ReleaseReader(Protocol):
    def latest(self) -> Version | None:
        """Ask for the published release marked as latest; raise UpdateError on failure."""
        ...

    def release(self, version: Version) -> Release:
        """Read the published release of this version; raise UpdateError on failure or without one."""
        ...


class UpdateRecords(Protocol):
    def read(self) -> UpdateRecord:
        """Return the stored record; an unreadable one counts as absent."""
        ...

    def write(self, record: UpdateRecord) -> None:
        """Replace the stored record; raise OSError on failure."""
        ...


class UpdateInstaller(Protocol):
    """How this build installs a version over itself. It holds at most one prepared update."""

    def prepare(
        self, version: Version, *, progress: Callable[[int], None], cancelled: Callable[[], bool],
    ) -> None:
        """Download and verify a version without changing the program; progress is in percent.

        The files belong to this window alone. Raise UpdateError on failure, which leaves none behind.
        """
        ...

    def apply(self, arguments: Sequence[str], *, replaced: Callable[[], None]) -> None:
        """Verify the prepared version again, install it and start it with the arguments.

        The caller holds the launch guard and lets this process end afterwards. Call replaced as
        soon as another process may start; without that call the guard is held until the process
        ends. Raise UpdateError on failure, after the prepared files are removed.
        """
        ...

    def discard(self) -> None:
        """Remove the files of an update that was not applied, also of one still being prepared.

        It raises nothing: a file that cannot be removed stays.
        """
        ...


@dataclass(frozen=True)
class UpdateServices:
    """The running build, what its checks need and, where it can replace itself, its installer."""

    build: Build
    releases: ReleaseReader
    records: UpdateRecords
    clock: Callable[[], datetime]
    installer: UpdateInstaller | None = None
