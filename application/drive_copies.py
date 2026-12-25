"""Google Drive statuses, the policy for copies of monthly backups and their list."""

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Protocol

from application.backups import BackupContent, BackupEntry, BackupView

LOGGER = logging.getLogger("utilitytracker.drive")

Cancelled = Callable[[], bool]


class DriveFailure(Enum):
    """Every reason a Drive operation can report; none carries response details."""

    CLIENT_UNAVAILABLE = "client_unavailable"
    STATE_UNAVAILABLE = "state_unavailable"
    PASSWORD_STORE_UNAVAILABLE = "password_store_unavailable"
    BROWSER_UNAVAILABLE = "browser_unavailable"
    ACCESS_DENIED = "access_denied"
    SCOPE_MISSING = "scope_missing"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    ACCESS_LOST = "access_lost"
    DRIVE_FULL = "drive_full"
    NETWORK = "network"
    GOOGLE_BUSY = "google_busy"
    REJECTED = "rejected"
    COPY_CHANGED = "copy_changed"
    BACKUPS_UNAVAILABLE = "backups_unavailable"
    UNEXPECTED = "unexpected"


class DriveError(Exception):
    def __init__(self, reason: DriveFailure):
        super().__init__(reason.value)
        self.reason = reason


class DriveConnection(Enum):
    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    CONNECT_AGAIN = "connect_again"


@dataclass(frozen=True)
class DriveCopyFailure:
    reason: DriveFailure
    time: datetime


@dataclass(frozen=True)
class DriveState:
    """The persisted part of the connection; the workspace id outlives a disconnect."""

    workspace: str | None = None
    connection: DriveConnection = DriveConnection.NOT_CONNECTED
    last_success: datetime | None = None
    last_failure: DriveCopyFailure | None = None


@dataclass(frozen=True)
class DriveView:
    connection: DriveConnection
    unavailable: DriveFailure | None
    last_success: datetime | None
    last_failure: DriveCopyFailure | None

    @property
    def can_connect(self) -> bool:
        return self.unavailable is None and self.connection is not DriveConnection.CONNECTED

    @property
    def can_copy(self) -> bool:
        return self.unavailable is None and self.connection is DriveConnection.CONNECTED

    @property
    def can_disconnect(self) -> bool:
        return self.connection is not DriveConnection.NOT_CONNECTED


@dataclass(frozen=True)
class DriveCopy:
    """A copy outside the Drive trash, made by any workspace of this app.

    date is when the database copy was made, stored when Drive received the content.
    """

    id: str
    workspace: str
    date: datetime
    size: int
    digest: str | None
    stored: datetime

    @property
    def month(self) -> str:
        return backup_month(self.date)


@dataclass(frozen=True)
class DriveListing:
    """Copies on Drive and the content digests of the local copies at the same time."""

    workspace: str
    copies: tuple[DriveCopy, ...]
    digests: Mapping[BackupEntry, str]


class DriveActivity(Enum):
    CONNECTING = "connecting"
    DISCONNECTING = "disconnecting"
    COPYING = "copying"
    LISTING = "listing"
    DOWNLOADING = "downloading"


@dataclass(frozen=True)
class DriveProblem:
    """A failed command; a failed copy is in DriveView.last_failure instead."""

    activity: DriveActivity
    reason: DriveFailure


@dataclass(frozen=True)
class DriveStatus:
    """What every window shows about Drive.

    revoked is the outcome of the last disconnect, until the next command.
    """

    view: DriveView
    activity: DriveActivity | None = None
    cancelling: bool = False
    problem: DriveProblem | None = None
    list_failure: DriveFailure | None = None
    listing: DriveListing | None = None
    revoked: bool | None = None

    @property
    def can_cancel(self) -> bool:
        return not self.cancelling and self.activity in (
            DriveActivity.CONNECTING, DriveActivity.DOWNLOADING,
        )


@dataclass(frozen=True)
class CopyRow:
    """A database copy kept locally, on Drive, or with the same content in both."""

    local: BackupEntry | None
    remote: DriveCopy | None
    other_workspace: bool = False

    @property
    def date(self) -> datetime:
        return self._source.date

    @property
    def size(self) -> int:
        return self._source.size

    @property
    def _source(self) -> BackupEntry | DriveCopy:
        source = self.local or self.remote
        assert source is not None
        return source


class DriveService(Protocol):
    """Drive, the password store and the state file; failures are DriveError only."""

    def client_available(self) -> bool: ...
    def read_state(self) -> DriveState: ...
    def write_state(self, state: DriveState) -> None: ...
    def new_workspace(self) -> str: ...
    def authorize(
        self, workspace: str, open_browser: Callable[[str], bool], cancelled: Cancelled,
    ) -> None:
        """Check the password store, ask in the browser and store the granted token."""
        ...

    def revoke(self, workspace: str, cancelled: Cancelled) -> bool:
        """Revoke the stored token at Google; return False when none is stored."""
        ...

    def forget(self, workspace: str) -> None:
        """Delete the stored token, if any."""
        ...

    def list_copies(self, workspace: str, cancelled: Cancelled) -> Sequence[DriveCopy]:
        """List copies of every workspace that this workspace's token can see."""
        ...

    def create_copy(self, workspace: str, content: BackupContent, cancelled: Cancelled) -> None: ...
    def replace_copy(
        self, workspace: str, copy: DriveCopy, content: BackupContent, cancelled: Cancelled,
    ) -> None: ...
    def trash_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> None: ...
    def read_retained(self, entry: BackupEntry) -> BackupContent | None:
        """Read a retained monthly file, or None when it is missing or was changed."""
        ...

    def digest_retained(self, entry: BackupEntry) -> str | None:
        """Return the digest that Drive would give the same content, or None as above."""
        ...

    def download_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> bytes:
        """Return content with the listed digest, or raise COPY_CHANGED."""
        ...


def backup_month(date: datetime) -> str:
    return date.strftime("%Y-%m")


@dataclass(frozen=True)
class CopyPlan:
    kept: tuple[str, ...]
    current: dict[str, DriveCopy]
    surplus: tuple[DriveCopy, ...]


def plan_copies(own: Iterable[DriveCopy], months: Iterable[str], retention: int) -> CopyPlan:
    """Choose what stays when copies of the given months join this workspace's copies.

    Kept months are newest first. The newest copy represents a month with several.
    """
    ordered = sorted(own, key=lambda copy: (copy.date, copy.id))
    current = {copy.month: copy for copy in ordered}
    kept = tuple(sorted(current.keys() | set(months), reverse=True)[:retention])
    surplus = tuple(
        copy for copy in ordered if copy.month not in kept or current[copy.month] is not copy
    )
    return CopyPlan(kept, current, surplus)


def copy_rows(
    local: Iterable[BackupEntry], listing: DriveListing | None,
) -> tuple[CopyRow, ...]:
    """Combine local and Drive copies, newest first.

    A local copy shares its row with one Drive copy of the same content and month,
    preferably this workspace's and of the same date.
    """
    entries = tuple(local)
    if listing is None:
        rows = [CopyRow(entry, None) for entry in entries]
    else:
        twins = sorted(
            (
                (entry, copy) for entry in entries for copy in listing.copies
                if copy.digest is not None and listing.digests.get(entry) == copy.digest
                and copy.month == backup_month(entry.date)
            ),
            key=lambda twin: (twin[1].workspace != listing.workspace, twin[1].date != twin[0].date),
        )
        paired: dict[BackupEntry, DriveCopy] = {}
        used: set[str] = set()
        for entry, copy in twins:
            if entry not in paired and copy.id not in used:
                paired[entry] = copy
                used.add(copy.id)
        rows = [
            CopyRow(entry, copy, copy is not None and copy.workspace != listing.workspace)
            for entry in entries for copy in (paired.get(entry),)
        ]
        rows.extend(
            CopyRow(None, copy, copy.workspace != listing.workspace)
            for copy in listing.copies if copy.id not in used
        )
    return tuple(sorted(rows, key=lambda row: row.date, reverse=True))


def _never() -> bool:
    return False


class DriveWorkflow:
    """Drive operations for one worker thread; every failure is a DriveError.

    Only view may be called from another thread. Operations do not run concurrently.
    """

    def __init__(self, service: DriveService, clock: Callable[[], datetime]):
        self._service = service
        self._clock = clock

    def view(self) -> DriveView:
        try:
            state = self._service.read_state()
        except DriveError as error:
            return DriveView(DriveConnection.NOT_CONNECTED, error.reason, None, None)
        unavailable = None if self._service.client_available() else DriveFailure.CLIENT_UNAVAILABLE
        return DriveView(state.connection, unavailable, state.last_success, state.last_failure)

    def connect(self, open_browser: Callable[[str], bool], cancelled: Cancelled = _never) -> None:
        """Ask for access in the browser; open_browser returns whether the page was opened."""
        def connecting() -> None:
            self._require_client()
            state = self._service.read_state()
            workspace = state.workspace
            if workspace is None:
                workspace = self._service.new_workspace()
                state = replace(state, workspace=workspace)
                self._service.write_state(state)
            self._service.authorize(workspace, open_browser, cancelled)
            failure = state.last_failure
            if failure is not None and failure.reason is DriveFailure.ACCESS_LOST:
                failure = None
            self._service.write_state(
                replace(state, connection=DriveConnection.CONNECTED, last_failure=failure),
            )

        self._perform(connecting)

    def disconnect(self, cancelled: Cancelled = _never) -> bool:
        """Remove the access; return False when it remains in the Google account."""
        def disconnecting() -> bool:
            state = self._service.read_state()
            if state.workspace is None:
                return True
            revoked = False
            try:
                revoked = self._service.revoke(state.workspace, cancelled)
            except DriveError as error:
                if error.reason is DriveFailure.CANCELLED:
                    raise
            try:
                self._service.forget(state.workspace)
            except DriveError:
                if not revoked:
                    raise
            self._service.write_state(DriveState(workspace=state.workspace))
            return revoked

        return self._perform(disconnecting)

    def run_automatic(self, backups: BackupView, cancelled: Cancelled = _never) -> None:
        """Upload retained months that Drive lacks, when connected and scheduled."""
        if backups.enabled and self.view().can_copy:
            self._perform(lambda: self._catch_up(backups, cancelled), copying=True)

    def copy_now(
        self, content: BackupContent, retention: int, cancelled: Cancelled = _never,
    ) -> None:
        """Store the content as its month's copy, replacing the one already there."""
        def copying() -> None:
            workspace = self._ready_workspace()
            month = backup_month(content.date)
            plan = plan_copies(self._own_copies(workspace, cancelled), (month,), retention)
            present = plan.current.get(month)
            if present is None:
                self._service.create_copy(workspace, content, cancelled)
            else:
                self._service.replace_copy(workspace, present, content, cancelled)
            self._record_success()
            self._trash(workspace, plan.surplus, cancelled)

        self._perform(self._ready_workspace)
        self._perform(copying, copying=True)

    def list_copies(self, backups: BackupView, cancelled: Cancelled = _never) -> DriveListing:
        """List the copies of every workspace and digest the local ones for comparison."""
        def listing() -> DriveListing:
            workspace = self._ready_workspace()
            copies = tuple(self._service.list_copies(workspace, cancelled))
            digests = {
                entry: digest for entry in backups.monthly
                if (digest := self._service.digest_retained(entry)) is not None
            }
            return DriveListing(workspace, copies, digests)

        return self._perform(listing)

    def download(self, copy: DriveCopy, cancelled: Cancelled = _never) -> BackupContent:
        """Return the content of a listed copy, held only in memory."""
        def downloading() -> BackupContent:
            workspace = self._ready_workspace()
            return BackupContent(
                self._service.download_copy(workspace, copy, cancelled), copy.date,
            )

        return self._perform(downloading)

    def _catch_up(self, backups: BackupView, cancelled: Cancelled) -> None:
        workspace = self._ready_workspace()
        local = {
            backup_month(entry.date): entry
            for entry in sorted(backups.monthly, key=lambda entry: entry.date)
        }
        own = self._own_copies(workspace, cancelled)
        plan = plan_copies(own, local, backups.retention)
        complete = True
        for month in plan.kept:
            if month in plan.current:
                continue
            content = self._service.read_retained(local[month])
            if content is None:
                complete = False
                continue
            self._service.create_copy(workspace, content, cancelled)
            self._record_success()
        if complete:
            self._trash(workspace, plan.surplus, cancelled)
        self._recognize_success(own)

    def _own_copies(self, workspace: str, cancelled: Cancelled) -> list[DriveCopy]:
        """Only these may be replaced or trashed."""
        return [
            copy for copy in self._service.list_copies(workspace, cancelled)
            if copy.workspace == workspace
        ]

    def _trash(
        self, workspace: str, copies: Iterable[DriveCopy], cancelled: Cancelled,
    ) -> None:
        for copy in copies:
            self._service.trash_copy(workspace, copy, cancelled)

    def _require_client(self) -> None:
        if not self._service.client_available():
            raise DriveError(DriveFailure.CLIENT_UNAVAILABLE)

    def _ready_workspace(self) -> str:
        self._require_client()
        state = self._service.read_state()
        if state.workspace is None or state.connection is not DriveConnection.CONNECTED:
            raise DriveError(DriveFailure.ACCESS_LOST)
        return state.workspace

    def _record_success(self) -> None:
        self._update_state(last_success=self._clock())

    def _recognize_success(self, own: Iterable[DriveCopy]) -> None:
        """Record a stored copy whose response was lost or whose record was forgotten."""
        recorded = self._service.read_state().last_success
        times = [copy.stored for copy in own]
        if recorded is not None:
            times.append(recorded)
        if times:
            self._update_state(last_success=max(times))

    def _update_state(self, **changes) -> None:
        state = self._service.read_state()
        changed = replace(state, **changes)
        if changed != state:
            self._service.write_state(changed)

    def _perform[Result](self, operation: Callable[[], Result], *, copying: bool = False) -> Result:
        """Run an operation and keep only the closed reason of its failure.

        The error is raised outside the handlers so that it chains nothing.
        """
        reason, kind = DriveFailure.UNEXPECTED, ""
        try:
            result = operation()
            if copying:
                self._update_state(last_failure=None)
            return result
        except DriveError as error:
            reason = error.reason
        except Exception as error:
            kind = type(error).__name__
        if reason is not DriveFailure.CANCELLED:
            LOGGER.info("Google Drive operation failed: %s %s", reason.value, kind)
            self._record_failure(reason, copying=copying)
        raise DriveError(reason)

    def _record_failure(self, reason: DriveFailure, *, copying: bool) -> None:
        changes: dict[str, object] = {}
        if copying:
            changes["last_failure"] = DriveCopyFailure(reason, self._clock())
        try:
            if (
                reason is DriveFailure.ACCESS_LOST
                and self._service.read_state().connection is DriveConnection.CONNECTED
            ):
                changes["connection"] = DriveConnection.CONNECT_AGAIN
            if changes:
                self._update_state(**changes)
        except DriveError as error:
            LOGGER.info("Google Drive state was not saved: %s", error.reason.value)
