"""Backup operations of one application process and the status its windows share."""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import Protocol

from application.backups import BackupEntry, BackupError, BackupWorkflow
from application.drive_copies import DriveWorkflow
from composition.drive_session import DriveSession
from presentation.command_errors import storage_error_message

LOGGER = logging.getLogger("utilitytracker.backups")


class BackupStateView(Protocol):
    """A window that shows the state of backup and Drive operations."""

    def backup_state_changed(self, busy: bool, *, inventory_changed: bool) -> None: ...
    def drive_state_changed(self) -> None: ...


class _DriveBackups:
    """Give Drive operations the session's only worker."""

    def __init__(self, session: "BackupSession", worker: ThreadPoolExecutor):
        self._session = session
        self._worker = worker

    def wait[Result](self, operation: Callable[[BackupWorkflow], Result]) -> Result:
        return self._worker.submit(operation, self._workflow()).result()

    def submit[Result](
        self, operation: Callable[[BackupWorkflow], Result],
        completed: Callable[[Result], None], failed: Callable[[Exception], None],
    ) -> None:
        workflow = self._workflow()
        self._session.submit(
            lambda: operation(workflow), completed, failed, inventory_changed=False,
        )

    def _workflow(self) -> BackupWorkflow:
        workflow = self._session.workflow
        if workflow is None:
            raise BackupError("Резервне копіювання недоступне")
        return workflow


class BackupSession:
    """Run one backup operation at a time on a worker thread and report on the main loop.

    Public members belong to the main loop's thread.
    Database locks may be released only after close.
    """

    def __init__(
        self, *, post: Callable[[Callable[[], None]], None], cancellation: Event,
        drive_workflow: DriveWorkflow | None = None, unavailable_reason: str | None = None,
    ):
        self._post = post
        self._cancellation = cancellation
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="backups")
        self._worker_idle: Callable[[], None] | None = None
        self._views: list[BackupStateView] = []
        self._drive = None if drive_workflow is None else DriveSession(
            drive_workflow, _DriveBackups(self, self._worker),
            post=post, changed=self._notify_drive,
        )
        self.workflow: BackupWorkflow | None = None
        self.unavailable_reason = unavailable_reason
        self.startup_error: str | None = None
        self.busy = False
        self.shutting_down = False

    @property
    def drive(self) -> DriveSession | None:
        """The Drive session, or None where copies on Drive are not offered."""
        return self._drive if self.workflow is not None else None

    def post(self, callback: Callable[[], None]) -> None:
        """Run a call on the main loop after the current one."""
        self._post(callback)

    def attach(self, view: BackupStateView) -> None:
        if view not in self._views:
            self._views.append(view)

    def detach(self, view: BackupStateView) -> None:
        if view in self._views:
            self._views.remove(view)

    def start(self, workflow: BackupWorkflow | None) -> None:
        """Offer backups of the opened database, then make the copies that are due."""
        self.workflow = workflow
        if workflow is not None:
            self.submit(workflow.run_monthly, self._monthly_finished, self._monthly_failed)

    def submit[Result](
        self, operation: Callable[[], Result],
        completed: Callable[[Result], None], failed: Callable[[Exception], None],
        *, inventory_changed: bool = True, origin: BackupStateView | None = None,
    ) -> None:
        """Run operation on the worker; origin is told nothing about a changed inventory."""
        if self.busy or self.shutting_down:
            failed(BackupError("Зачекайте на завершення операції з резервними копіями"))
            return

        def deliver(future: Future[Result]) -> None:
            self.busy = False
            if self.shutting_down:
                self._report_idle()
                return
            try:
                result = future.result()
            except Exception as error:
                failed(error)
            else:
                completed(result)
            self._notify(inventory_changed=inventory_changed, origin=origin)

        self.busy = True
        future = self._worker.submit(operation)
        future.add_done_callback(lambda done: self._post(lambda: deliver(done)))
        self._notify()

    def begin_shutdown(self, worker_idle: Callable[[], None] | None = None) -> None:
        """Cancel running work, and call worker_idle on the main loop once it has stopped.

        Keep the main loop running until then, so that it stays responsive.
        """
        self.shutting_down = True
        self._cancellation.set()
        if self._drive is not None:
            self._drive.close()
        if worker_idle is not None:
            self._worker_idle = worker_idle
            if not self.busy:
                self._report_idle()

    def close(self) -> None:
        """Cancel running work and wait until the worker no longer uses the database."""
        self.begin_shutdown()
        self._worker.shutdown(wait=True, cancel_futures=True)

    def _report_idle(self) -> None:
        idle, self._worker_idle = self._worker_idle, None
        if idle is not None:
            idle()

    def _monthly_finished(self, _entry: BackupEntry | None) -> None:
        self._start_automatic_drive_copies()

    def _monthly_failed(self, error: Exception) -> None:
        self.startup_error = storage_error_message(error)
        LOGGER.warning("Scheduled database backup failed: %s", error)
        self._start_automatic_drive_copies()

    def _start_automatic_drive_copies(self) -> None:
        if self.drive is not None:
            self.drive.start_automatic()

    def _notify(
        self, *, inventory_changed: bool = False, origin: BackupStateView | None = None,
    ) -> None:
        for view in tuple(self._views):
            view.backup_state_changed(
                self.busy, inventory_changed=inventory_changed and view is not origin,
            )

    def _notify_drive(self) -> None:
        for view in tuple(self._views):
            view.drive_state_changed()
