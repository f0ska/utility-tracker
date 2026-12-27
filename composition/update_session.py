"""Checks for a newer version and its installation in one application process, with the status its windows share."""

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from typing import Protocol

from application.backups import OtherProcessError
from application.updates import (
    InstallStage,
    UpdateCancelled,
    UpdateError,
    UpdateFailure,
    UpdateInstaller,
    UpdateRecord,
    UpdateServices,
    UpdateStatus,
    Version,
    check_is_due,
    latest_record,
    offered_version,
)
from composition.backup_session import BackupSession

LOGGER = logging.getLogger("utilitytracker.updates")


class UpdateStateView(Protocol):
    """A window that shows the state of updates."""

    def update_state_changed(self) -> None: ...


class UpdateSession:
    """Run one request to GitHub at a time on a daemon thread, which nothing waits for.

    Public members belong to the main loop's thread; post schedules a call there. restart ends the
    main loop, and the installer it receives is applied once the locks of the process are released.
    """

    def __init__(
        self, services: UpdateServices, *, post: Callable[[Callable[[], None]], None], copies: Path,
        backups: BackupSession | None = None, restart: Callable[[UpdateInstaller], None] | None = None,
    ):
        self.copies = copies
        self._services = services
        self._post = post
        self._backups = backups
        self._restart = restart
        self._views: list[UpdateStateView] = []
        self._closed = Event()
        self._running = False
        self._handed_over = False
        build = services.build
        self._record = services.records.read() if build.checks_updates else UpdateRecord()
        self._record_written = True
        self.status = UpdateStatus(
            build, offer=offered_version(build, self._record.found), installable=services.installer is not None,
        )

    def attach(self, view: UpdateStateView) -> None:
        if view not in self._views:
            self._views.append(view)

    def detach(self, view: UpdateStateView) -> None:
        if view in self._views:
            self._views.remove(view)

    def close(self) -> None:
        """Drop the result of running work and the files of an update that is not to be applied."""
        self._closed.set()
        if self._services.installer is not None and not self._handed_over:
            self._services.installer.discard()

    # Checks

    def check_when_due(self) -> None:
        """Check quietly once a day: only a newer version becomes visible."""
        if self._running or not self.status.build.checks_updates:
            return
        self._read_record()
        if check_is_due(self._record, self._services.clock()):
            self._start_check()

    def check(self) -> None:
        """Check for the user, who sees the progress and the result, also of a check already running."""
        if not self.status.build.checks_updates or self.status.stage is not None:
            return
        if not self._running:
            self._read_record()
            self._start_check()
        self._update(checking=True, up_to_date=False, failure=None, install_failure=None)

    def _read_record(self) -> None:
        """Take over a later check of another window."""
        latest = latest_record(
            self._record, self._services.records.read(), self._services.clock(), own_written=self._record_written,
        )
        if latest != self._record:
            self._record, self._record_written = latest, True
            self._update(offer=offered_version(self.status.build, latest.found))

    def _write_record(self, record: UpdateRecord) -> None:
        self._record = record
        try:
            self._services.records.write(record)
            self._record_written = True
        except OSError as error:
            self._record_written = False
            LOGGER.info("The last check for a newer version was not recorded: %s", error)

    def _start_check(self) -> None:
        self._write_record(replace(self._record, last_check=self._services.clock()))
        self._start(self._services.releases.latest, self._finish_check)

    def _finish_check(self, found: Version | None, failure: UpdateFailure | None) -> None:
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
            # A failed installation concerns the version offered before.
            install_failure=self.status.install_failure if offer == self.status.offer else None,
        )

    # Installation

    def install(self) -> None:
        """Download and verify the offered version, after a running check."""
        if not self.status.installable or self.status.offer is None or self.status.stage is not None:
            return
        self._update(
            stage=InstallStage.DOWNLOADING, installing=self.status.offer, progress=0,
            failure=None, install_failure=None,
        )
        self._continue()

    def _continue(self) -> None:
        version, installer = self.status.installing, self._services.installer
        if self._running or self.status.stage is not InstallStage.DOWNLOADING:
            return
        assert version is not None and installer is not None

        def progress(percent: int) -> None:
            self._post(lambda: self._show_progress(percent))

        self._start(
            lambda: installer.prepare(version, progress=progress, cancelled=self._closed.is_set),
            self._finish_preparation,
        )

    def _show_progress(self, percent: int) -> None:
        if not self._closed.is_set():
            self._update(progress=percent)

    def _finish_preparation(self, _result: None, failure: UpdateFailure | None) -> None:
        if failure is None:
            self._update(stage=InstallStage.PREPARED)
        else:
            LOGGER.info("The new version was not prepared: %s", failure.value)
            self._update(stage=None, install_failure=failure)

    def restart(self) -> None:
        """Copy the database while the windows take no input, then restart into the prepared version."""
        if self.status.stage is not InstallStage.PREPARED:
            return
        backups, installer, version = self._backups, self._services.installer, self.status.build.version
        assert backups is not None and installer is not None and version is not None
        workflow = backups.workflow
        if workflow is None or backups.busy:
            self._refuse_restart(UpdateFailure.BACKUPS_BUSY)
            return
        self._update(stage=InstallStage.COPYING, failure=None, install_failure=None)

        def copied(path: Path) -> None:
            LOGGER.info("The database was copied before the update to %s", path)
            assert self._restart is not None
            self._handed_over = True
            self._restart(installer)

        def failed(error: Exception) -> None:
            LOGGER.info("The database was not copied before the update: %s", error)
            other = isinstance(error, OtherProcessError)
            reason = UpdateFailure.OTHER_WINDOWS if other else UpdateFailure.COPY_FAILED
            # The focus returns only to a control that the end of the backup work has enabled again.
            self._post(lambda: self._refuse_restart(reason))

        backups.submit(lambda: workflow.create_update_copy(str(version)), copied, failed, inventory_changed=False)

    def _refuse_restart(self, failure: UpdateFailure) -> None:
        self._update(stage=InstallStage.PREPARED, failure=None, install_failure=failure)

    # Work of both

    def _update(self, **changes) -> None:
        self.status = replace(self.status, **changes)
        for view in tuple(self._views):
            view.update_state_changed()

    def _start[Result](
        self, operation: Callable[[], Result], finish: Callable[[Result | None, UpdateFailure | None], None],
    ) -> None:
        self._running = True
        Thread(target=self._run, args=(operation, finish), name="updates", daemon=True).start()

    def _run[Result](
        self, operation: Callable[[], Result], finish: Callable[[Result | None, UpdateFailure | None], None],
    ) -> None:
        """Run the operation on its thread and report its outcome on the main loop."""
        result = failure = None
        try:
            result = operation()
        except UpdateCancelled:
            return
        except UpdateError as error:
            failure = error.reason
        except Exception as error:
            LOGGER.info("An operation with a newer version failed: %s", type(error).__name__)
            failure = UpdateFailure.UNEXPECTED

        def deliver() -> None:
            if self._closed.is_set():
                return
            self._running = False
            finish(result, failure)
            self._continue()

        if not self._closed.is_set():
            self._post(deliver)
