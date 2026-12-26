"""A Google Drive that lives in memory, for scenarios of both desktops."""
from hashlib import sha256
from itertools import count
from threading import Event

from adapters.google_drive.retained import digest_retained, read_retained
from application.drive_copies import (
    DriveConnection,
    DriveCopy,
    DriveError,
    DriveFailure,
    DriveState,
)


class MemoryDrive:
    """A Drive service whose steps a test can hold, fail and count."""

    def __init__(self, *, connected=True):
        self.state = DriveState(
            "here", DriveConnection.CONNECTED if connected else DriveConnection.NOT_CONNECTED,
        )
        self.client = True
        self.copies = {}
        self.failures = {}
        self.calls = []
        self.held = {}
        self._numbers = count()

    def hold(self, step):
        """Block a step until the returned event is set."""
        reached, release = Event(), Event()
        self.held[step] = (reached, release)
        return reached, release

    def _step(self, step, cancelled=lambda: False):
        self.calls.append(step)
        if step in self.held:
            reached, release = self.held[step]
            reached.set()
            while not release.wait(0.01):
                if cancelled():
                    raise DriveError(DriveFailure.CANCELLED)
            del self.held[step]
        if step in self.failures:
            raise DriveError(self.failures.pop(step))

    def add(self, workspace, date, content):
        key = f"copy-{next(self._numbers)}"
        self.copies[key] = (
            DriveCopy(key, workspace, date, len(content), sha256(content).hexdigest(), date), content,
        )

    def client_available(self):
        return self.client

    def read_state(self):
        return self.state

    def write_state(self, state):
        self.state = state

    def new_workspace(self):
        return "here"

    def authorize(self, workspace, open_browser, cancelled):
        self.calls.append("authorize")
        if not open_browser("https://accounts.invalid/"):
            raise DriveError(DriveFailure.BROWSER_UNAVAILABLE)
        self._step("consent", cancelled)

    def revoke(self, workspace, cancelled):
        self._step("revoke", cancelled)
        return True

    def forget(self, workspace):
        self._step("forget")

    def list_copies(self, workspace, cancelled):
        self._step("list", cancelled)
        return [copy for copy, _content in self.copies.values()]

    def create_copy(self, workspace, content, cancelled):
        self._step("create", cancelled)
        self.add(workspace, content.date, content.content)

    def replace_copy(self, workspace, copy, content, cancelled):
        self._step("replace", cancelled)
        del self.copies[copy.id]
        self.add(workspace, content.date, content.content)

    def trash_copy(self, workspace, copy, cancelled):
        self._step("trash", cancelled)
        del self.copies[copy.id]

    def read_retained(self, entry):
        return read_retained(entry)

    def digest_retained(self, entry):
        return digest_retained(entry)

    def download_copy(self, workspace, copy, cancelled):
        self._step("download", cancelled)
        return self.copies[copy.id][1]
