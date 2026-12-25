"""The Drive state file: workspace id, connection status and copy outcomes."""

import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from application.drive_copies import (
    DriveConnection,
    DriveCopyFailure,
    DriveError,
    DriveFailure,
    DriveState,
)


def _encode(state: DriveState) -> bytes:
    failure = state.last_failure
    return json.dumps({
        "workspace": state.workspace,
        "connection": state.connection.value,
        "last_success": state.last_success.isoformat() if state.last_success else None,
        "last_failure": {
            "reason": failure.reason.value, "time": failure.time.isoformat(),
        } if failure else None,
    }).encode()


def _decode(content: bytes) -> DriveState:
    data = json.loads(content)
    workspace = data["workspace"]
    connection = DriveConnection(data["connection"])
    if workspace is not None:
        UUID(workspace)
    elif connection is not DriveConnection.NOT_CONNECTED:
        raise ValueError("A connection needs a workspace id")
    success, failure = data["last_success"], data["last_failure"]
    return DriveState(
        workspace, connection,
        datetime.fromisoformat(success) if success is not None else None,
        DriveCopyFailure(
            DriveFailure(failure["reason"]), datetime.fromisoformat(failure["time"]),
        ) if failure is not None else None,
    )


class DriveStateFile:
    def __init__(self, path: Path):
        self._path = path

    def read(self) -> DriveState:
        try:
            return _decode(self._path.read_bytes())
        except FileNotFoundError:
            return DriveState()
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            pass
        raise DriveError(DriveFailure.STATE_UNAVAILABLE)

    def write(self, state: DriveState) -> None:
        try:
            self._publish(_encode(state))
            return
        except OSError:
            pass
        raise DriveError(DriveFailure.STATE_UNAVAILABLE)

    def _publish(self, content: bytes) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self._path.parent, prefix=".google-drive-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self._path)
            finally:
                temporary.unlink(missing_ok=True)
