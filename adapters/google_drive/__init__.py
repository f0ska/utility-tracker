"""Google Drive storage for database copies."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from application.backups import BackupContent, BackupEntry
from application.desktop.household_workflow import kyiv_clock
from application.drive_copies import (
    Cancelled,
    DriveCopy,
    DriveError,
    DriveState,
    DriveWorkflow,
)
from paths import user_config_dir, user_state_dir

from .authorization import GoogleAuthorization
from .client import read_client
from .files import DriveFiles
from .retained import digest_retained, read_retained
from .state import DriveStateFile
from .tokens import SystemPasswordTokens, TokenStore
from .transport import GOOGLE, Endpoints, Transport


class GoogleDrive:
    """Compose the Drive service from its files, authorization and Drive requests."""

    def __init__(
        self, *, client_file: Path, state_file: Path, tokens: TokenStore,
        endpoints: Endpoints, transport: Transport, authorization_timeout: float,
    ):
        self._client_file = client_file
        self._state = DriveStateFile(state_file)
        self._authorization = GoogleAuthorization(
            client_file, tokens, endpoints, transport, authorization_timeout,
        )
        self._files = DriveFiles(self._authorization, endpoints, transport)

    def client_available(self) -> bool:
        try:
            read_client(self._client_file)
        except DriveError:
            return False
        return True

    def read_state(self) -> DriveState:
        return self._state.read()

    def write_state(self, state: DriveState) -> None:
        self._state.write(state)

    def new_workspace(self) -> str:
        return str(uuid4())

    def authorize(
        self, workspace: str, open_browser: Callable[[str], bool], cancelled: Cancelled,
    ) -> None:
        self._authorization.authorize(workspace, open_browser, cancelled)

    def revoke(self, workspace: str, cancelled: Cancelled) -> bool:
        return self._authorization.revoke(workspace, cancelled)

    def forget(self, workspace: str) -> None:
        self._authorization.forget(workspace)

    def list_copies(self, workspace: str, cancelled: Cancelled) -> list[DriveCopy]:
        return self._files.list_copies(workspace, cancelled)

    def create_copy(self, workspace: str, content: BackupContent, cancelled: Cancelled) -> None:
        self._files.create_copy(workspace, content, cancelled)

    def replace_copy(
        self, workspace: str, copy: DriveCopy, content: BackupContent, cancelled: Cancelled,
    ) -> None:
        self._files.replace_copy(workspace, copy, content, cancelled)

    def trash_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> None:
        self._files.trash_copy(workspace, copy, cancelled)

    def read_retained(self, entry: BackupEntry) -> BackupContent | None:
        return read_retained(entry)

    def digest_retained(self, entry: BackupEntry) -> str | None:
        return digest_retained(entry)

    def download_copy(self, workspace: str, copy: DriveCopy, cancelled: Cancelled) -> bytes:
        return self._files.download_copy(workspace, copy, cancelled)


def build_drive_workflow(
    *, client_file: Path | None = None, state_file: Path | None = None,
    tokens: TokenStore | None = None, endpoints: Endpoints = GOOGLE,
    transport: Transport | None = None, authorization_timeout: float = 300,
    clock: Callable[[], datetime] = kyiv_clock,
) -> DriveWorkflow:
    """Build the Drive workflow without touching the network or the password store."""
    return DriveWorkflow(GoogleDrive(
        client_file=client_file or user_config_dir() / "google-client.json",
        state_file=state_file or Path(user_state_dir()) / "google-drive.json",
        tokens=tokens or SystemPasswordTokens(),
        endpoints=endpoints,
        transport=transport or Transport(),
        authorization_timeout=authorization_timeout,
    ), clock)
