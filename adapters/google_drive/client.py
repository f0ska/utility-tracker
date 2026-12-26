"""The desktop OAuth client file downloaded from Google Cloud."""

import json
from dataclasses import dataclass, field
from pathlib import Path

from application.drive_copies import DriveError, DriveFailure


@dataclass(frozen=True)
class OAuthClient:
    id: str
    secret: str | None = field(repr=False)

    def parameters(self) -> dict[str, str]:
        parameters = {"client_id": self.id}
        if self.secret is not None:
            parameters["client_secret"] = self.secret
        return parameters


def read_client(path: Path) -> OAuthClient:
    try:
        installed = json.loads(path.read_text(encoding="utf-8"))["installed"]
        client = installed["client_id"]
        secret = installed.get("client_secret")
        if isinstance(client, str) and client.strip() and (secret is None or isinstance(secret, str)):
            return OAuthClient(client, secret or None)
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        pass
    raise DriveError(DriveFailure.CLIENT_UNAVAILABLE)
