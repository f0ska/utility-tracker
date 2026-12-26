"""Checks for a newer version in one application process and the status its windows share."""

import logging
from collections.abc import Callable
from dataclasses import replace
from threading import Event, Thread
from typing import Protocol

from application.updates import (
    UpdateError,
    UpdateFailure,
    UpdateRecord,
    UpdateServices,
    UpdateStatus,
    Version,
    check_is_due,
    latest_record,
    offered_version,
)

LOGGER = logging.getLogger("utilitytracker.updates")


class UpdateStateView(Protocol):
    """A window that shows the state of updates."""

    def update_state_changed(self) -> None: ...


class UpdateSession:
    """Run one check at a time on a daemon thread, which nothing waits for.

    Public members belong to the main loop's thread; post schedules a call there.
    """

    def __init__(self, services: UpdateServices, *, post: Callable[[Callable[[], None]], None]):
        self._services = services
        self._post = post
        self._views: list[UpdateStateView] = []
        self._closed = Event()
        self._running = False
        build = services.build
        self._record = services.records.read() if build.checks_updates else UpdateRecord()
        self.status = UpdateStatus(build, offer=offered_version(build, self._record.found))

    def attach(self, view: UpdateStateView) -> None:
        if view not in self._views:
            self._views.append(view)

    def detach(self, view: UpdateStateView) -> None:
        if view in self._views:
            self._views.remove(view)

    def close(self) -> None:
        """Drop the result of a running check."""
        self._closed.set()

    def check_when_due(self) -> None:
        """Check quietly once a day: only a newer version becomes visible."""
        if self._running or not self.status.build.checks_updates:
            return
        self._read_record()
        if check_is_due(self._record, self._services.clock()):
            self._start()

    def check(self) -> None:
        """Check for the user, who sees the progress and the result, also of a check already running."""
        if not self.status.build.checks_updates:
            return
        if not self._running:
            self._read_record()
            self._start()
        self._update(checking=True, up_to_date=False, failure=None)

    def _read_record(self) -> None:
        """Take over a later check of another window."""
        latest = latest_record(self._record, self._services.records.read(), self._services.clock())
        if latest != self._record:
            self._record = latest
            self._update(offer=offered_version(self.status.build, latest.found))

    def _write_record(self, record: UpdateRecord) -> None:
        self._record = record
        try:
            self._services.records.write(record)
        except OSError as error:
            LOGGER.info("The last check for a newer version was not recorded: %s", error)

    def _start(self) -> None:
        self._running = True
        self._write_record(replace(self._record, last_check=self._services.clock()))
        Thread(target=self._run, name="updates", daemon=True).start()

    def _finish(self, found: Version | None, failure: UpdateFailure | None) -> None:
        if self._closed.is_set():
            return
        self._running = False
        commanded = self.status.checking
        if failure is not None:
            LOGGER.info("The check for a newer version failed: %s", failure.value)
            self._update(checking=False, failure=failure if commanded else self.status.failure)
            return
        self._write_record(replace(self._record, found=found))
        offer = offered_version(self.status.build, found)
        self._update(
            offer=offer, checking=False, failure=None,
            up_to_date=offer is None and (commanded or self.status.up_to_date),
        )

    def _update(self, **changes) -> None:
        self.status = replace(self.status, **changes)
        for view in tuple(self._views):
            view.update_state_changed()

    def _run(self) -> None:
        """Ask for the latest release; runs on the thread of the check."""
        found = failure = None
        try:
            found = self._services.releases.latest()
        except UpdateError as error:
            failure = error.reason
        except Exception as error:
            LOGGER.info("The check for a newer version failed: %s", type(error).__name__)
            failure = UpdateFailure.UNEXPECTED
        if not self._closed.is_set():
            self._post(lambda: self._finish(found, failure))
