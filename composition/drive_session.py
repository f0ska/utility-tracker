"""Google Drive operations of one application process and the status its windows share."""

import logging
from collections.abc import Callable
from dataclasses import replace
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import Protocol

from application.backups import BackupContent, BackupError, BackupView, BackupWorkflow
from application.drive_copies import (
    DriveActivity,
    DriveConnection,
    DriveCopy,
    DriveError,
    DriveFailure,
    DriveProblem,
    DriveStatus,
    DriveWorkflow,
)

LOGGER = logging.getLogger("utilitytracker.drive")


class BackupRunner(Protocol):
    """The existing backup executor, the only place where backup operations run."""

    def wait[Result](self, operation: Callable[[BackupWorkflow], Result]) -> Result:
        """Run an operation after those already submitted; called on the Drive thread."""
        ...

    def submit[Result](
        self, operation: Callable[[BackupWorkflow], Result],
        completed: Callable[[Result], None], failed: Callable[[Exception], None],
    ) -> None:
        """Run a user's operation in the background and answer on the main loop."""
        ...


class DriveSession:
    """Run one Drive operation at a time on a daemon thread, which nothing waits for.

    Public members belong to the main loop's thread; post schedules a call there.
    """

    def __init__(
        self, workflow: DriveWorkflow, backups: BackupRunner, *,
        post: Callable[[Callable[[], None]], None], changed: Callable[[], None],
    ):
        self._workflow = workflow
        self._backups = backups
        self._post = post
        self._changed = changed
        self._closed = Event()
        self._cancelled = Event()
        self._automatic_due = False
        self.status = DriveStatus(workflow.view())

    def close(self) -> None:
        """Cancel the running operation and drop its results."""
        self._closed.set()

    def start_automatic(self) -> None:
        """Run the automatic pass now, or after the running operation."""
        self._automatic_due = True
        self._continue()

    def refresh(self) -> None:
        """Read the recorded connection again and list the copies on Drive."""
        if self.status.activity is not None:
            return
        self._update(view=self._workflow.view())
        if self.status.view.can_copy:
            self._start(DriveActivity.LISTING, self._list)

    def connect(self, open_browser: Callable[[str], bool]) -> None:
        def opened(url: str) -> bool:
            return self._ask_main_loop(lambda: open_browser(url))

        def connecting() -> None:
            self._workflow.connect(opened, self._stopped)
            self._list()
            self._copy_retained()

        self._command(DriveActivity.CONNECTING, connecting)

    def disconnect(self) -> None:
        def disconnecting() -> None:
            self._report(revoked=self._workflow.disconnect(self._closed.is_set))

        self._command(DriveActivity.DISCONNECTING, disconnecting)

    def copy_now(self) -> None:
        def prepare(workflow: BackupWorkflow) -> tuple[BackupContent, int]:
            return workflow.copy_current(), workflow.view().retention

        def prepared(result: tuple[BackupContent, int]) -> None:
            def copying() -> None:
                self._copy(lambda: self._workflow.copy_now(*result, self._closed.is_set))

            self._start(DriveActivity.COPYING, copying)

        def failed(error: Exception) -> None:
            LOGGER.info("The current database was not copied for Google Drive: %s", error)
            self._finish(DriveProblem(DriveActivity.COPYING, DriveFailure.BACKUPS_UNAVAILABLE))

        if self.status.activity is None:
            self._update(activity=DriveActivity.COPYING, problem=None, revoked=None)
            self._backups.submit(prepare, prepared, failed)

    def download(
        self, copy: DriveCopy, completed: Callable[[BackupContent], None],
        wanted: Callable[[], bool],
    ) -> None:
        """Pass the content to completed while it is still wanted; keep it nowhere else."""
        def downloading() -> None:
            try:
                content = self._workflow.download(
                    copy, lambda: self._stopped() or not wanted(),
                )
            except DriveError as error:
                if error.reason is DriveFailure.COPY_CHANGED:
                    self._report(problem=DriveProblem(DriveActivity.DOWNLOADING, error.reason))
                    self._list()
                raise
            self._post(lambda: deliver(content))

        def deliver(content: BackupContent) -> None:
            if not self._stopped() and wanted():
                completed(content)

        self._command(DriveActivity.DOWNLOADING, downloading)

    def cancel(self) -> None:
        if self.status.can_cancel:
            self._cancelled.set()
            self._update(cancelling=True)

    def _command(self, activity: DriveActivity, operation: Callable[[], None]) -> None:
        if self.status.activity is None:
            self._start(activity, operation, problem=None, revoked=None)

    def _start(
        self, activity: DriveActivity, operation: Callable[[], None], **changes,
    ) -> None:
        self._cancelled.clear()
        self._update(activity=activity, **changes)
        Thread(
            target=self._run, args=(activity, operation), name="google-drive", daemon=True,
        ).start()

    def _finish(self, problem: DriveProblem | None) -> None:
        self._update(
            activity=None, cancelling=False, view=self._workflow.view(),
            problem=problem or self.status.problem,
        )
        self._continue()

    def _continue(self) -> None:
        if not self._automatic_due or self.status.activity is not None or self._closed.is_set():
            return
        self._automatic_due = False
        if self.status.view.can_copy:
            self._start(DriveActivity.COPYING, self._copy_retained)

    def _update(self, **changes) -> None:
        if self._closed.is_set():
            return
        status = replace(self.status, **changes)
        if status.view.connection is not DriveConnection.CONNECTED:
            status = replace(status, listing=None, list_failure=None)
        self.status = status
        self._changed()

    # The members below run on the Drive thread.

    def _run(self, activity: DriveActivity, operation: Callable[[], None]) -> None:
        reason = None
        try:
            operation()
        except DriveError as error:
            reason = error.reason
        except Exception as error:
            LOGGER.info("Google Drive operation failed: %s", type(error).__name__)
            reason = DriveFailure.UNEXPECTED
        failed = reason not in (None, DriveFailure.CANCELLED)
        problem = DriveProblem(activity, reason) if reason is not None and failed else None
        self._post(lambda: self._finish(problem))

    def _report(self, **changes) -> None:
        view = self._workflow.view()
        self._post(lambda: self._update(view=view, **changes))

    def _stopped(self) -> bool:
        return self._cancelled.is_set() or self._closed.is_set()

    def _ask_main_loop(self, question: Callable[[], bool]) -> bool:
        answers: SimpleQueue[bool] = SimpleQueue()
        self._post(lambda: answers.put(not self._stopped() and question()))
        while True:
            try:
                return answers.get(timeout=0.1)
            except Empty:
                if self._stopped():
                    raise DriveError(DriveFailure.CANCELLED) from None

    def _inventory(self) -> BackupView:
        try:
            return self._backups.wait(BackupWorkflow.view)
        except BackupError as error:
            LOGGER.info("Backup inventory is unavailable to Google Drive: %s", error)
        raise DriveError(DriveFailure.BACKUPS_UNAVAILABLE)

    def _copy_retained(self) -> None:
        try:
            backups = self._inventory()
        except DriveError as error:
            self._report(problem=DriveProblem(DriveActivity.COPYING, error.reason))
            return
        if backups.enabled and self._workflow.view().can_copy:
            self._copy(lambda: self._workflow.run_automatic(backups, self._closed.is_set))

    def _copy(self, operation: Callable[[], None]) -> None:
        """Copy and list whatever the outcome, which the workflow records itself."""
        self._report(activity=DriveActivity.COPYING)
        try:
            operation()
        except DriveError:
            pass
        self._list()

    def _list(self) -> None:
        if not self._workflow.view().can_copy:
            return
        self._report(activity=DriveActivity.LISTING)
        try:
            listing = self._workflow.list_copies(self._inventory(), self._closed.is_set)
        except DriveError as error:
            self._report(listing=None, list_failure=error.reason)
        else:
            self._report(listing=listing, list_failure=None)
