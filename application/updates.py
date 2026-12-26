"""Versions of the program: which build runs, when it asks for a newer one and what it offers."""

import re
from collections.abc import Callable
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

    @property
    def checks_updates(self) -> bool:
        return self.packaged and self.version is not None


class UpdateFailure(Enum):
    NETWORK = "network"
    SERVICE_BUSY = "service-busy"
    UNEXPECTED = "unexpected"


class UpdateError(Exception):
    def __init__(self, reason: UpdateFailure):
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class UpdateRecord:
    """What is kept between starts: when the last check began and what the last successful one found."""

    last_check: datetime | None = None
    found: Version | None = None


def latest_record(own: UpdateRecord, stored: UpdateRecord, now: datetime) -> UpdateRecord:
    """Choose the last check of all running windows.

    A failed write leaves the stored record behind the own one. A time that the clock has not
    reached says nothing about the order.
    """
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


@dataclass(frozen=True)
class UpdateStatus:
    """What the windows show. A quiet check changes only the offer."""

    build: Build
    offer: Version | None = None
    # The user's own check runs, found nothing newer, or failed.
    checking: bool = False
    up_to_date: bool = False
    failure: UpdateFailure | None = None


class ReleaseReader(Protocol):
    def latest(self) -> Version | None:
        """Ask for the published release marked as latest; raise UpdateError on failure."""
        ...


class UpdateRecords(Protocol):
    def read(self) -> UpdateRecord:
        """Return the stored record; an unreadable one counts as absent."""
        ...

    def write(self, record: UpdateRecord) -> None:
        """Replace the stored record; raise OSError on failure."""
        ...


@dataclass(frozen=True)
class UpdateServices:
    """The running build and what its checks need."""

    build: Build
    releases: ReleaseReader
    records: UpdateRecords
    clock: Callable[[], datetime]
