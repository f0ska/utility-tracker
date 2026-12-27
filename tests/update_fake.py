"""Stand-ins for the published releases, the record of the last check and the installation."""
from datetime import UTC, datetime, timedelta
from threading import Event

from application.updates import (
    Build,
    Release,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
    UpdateRecord,
    UpdateServices,
    Version,
)


class MemoryUpdates:
    """The releases, the stored record and the clock of a test; its services belong to one process."""

    def __init__(self, latest=None):
        self.latest_release: Version | None = latest
        self.failure: UpdateFailure | None = None
        self.requests: list[datetime] = []
        # A check waits here, so that a test can act while it runs.
        self.answer = Event()
        self.answer.set()
        self.now = datetime(2026, 6, 20, 9, 30, tzinfo=UTC)
        self.record = UpdateRecord()
        self.write_failure: OSError | None = None

    def services(
        self, version: Version | None = Version(1, 2, 3), *, packaged=True, installer=None,
    ) -> UpdateServices:
        return UpdateServices(Build(packaged, version), self, self, lambda: self.now, installer)

    def pass_time(self, **span):
        self.now += timedelta(**span)

    def latest(self):
        self.requests.append(self.now)
        self.answer.wait(10)
        if self.failure is not None:
            raise UpdateError(self.failure)
        return self.latest_release

    def release(self, version: Version) -> Release:
        return Release(version, ())

    def read(self):
        return self.record

    def write(self, record):
        if self.write_failure is not None:
            raise self.write_failure
        self.record = record


class MemoryInstaller:
    """An installer whose downloads the test finishes, and which only records what it is told."""

    def __init__(self):
        self.failure: UpdateFailure | None = None
        self.versions: list[Version] = []
        self.answer = Event()
        self.discarded = 0

    def prepare(self, version, *, progress, cancelled):
        self.versions.append(version)
        progress(42)
        while not self.answer.wait(0.01):
            if cancelled():
                raise UpdateCancelled
        if self.failure is not None:
            raise UpdateError(self.failure)

    def apply(self, arguments, *, replaced) -> None:
        raise AssertionError("Only the process runner applies an update")

    def discard(self):
        self.discarded += 1
