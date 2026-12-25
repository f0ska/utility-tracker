"""OAuth access for one workspace: consent in the browser, tokens and revocation."""

import secrets
from base64 import urlsafe_b64encode
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode

from application.drive_copies import Cancelled, DriveError, DriveFailure

from .client import read_client
from .redirect import RedirectListener
from .tokens import TokenStore
from .transport import Endpoints, Response, Transport

SCOPE = "https://www.googleapis.com/auth/drive.file"
_FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class GoogleAuthorization:
    def __init__(
        self, client_file: Path, tokens: TokenStore, endpoints: Endpoints,
        transport: Transport, timeout: float,
    ):
        self._client_file = client_file
        self._tokens = tokens
        self._endpoints = endpoints
        self._transport = transport
        self._timeout = timeout
        # (workspace, access token, monotonic expiry); never written to disk.
        self._access: tuple[str, str, float] | None = None

    def authorize(
        self, workspace: str, open_browser: Callable[[str], bool], cancelled: Cancelled,
    ) -> None:
        client = read_client(self._client_file)
        self._tokens.read(workspace)  # An unusable store must fail before the browser opens.
        verifier = secrets.token_urlsafe(64)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with RedirectListener() as listener:
            query = urlencode({
                "client_id": client.id,
                "redirect_uri": listener.address,
                "response_type": "code",
                "scope": SCOPE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": listener.state,
                "access_type": "offline",
                "prompt": "consent",
            })
            if not open_browser(f"{self._endpoints.authorization}?{query}"):
                raise DriveError(DriveFailure.BROWSER_UNAVAILABLE)
            code = listener.wait(self._timeout, cancelled)
        response = self._request_token({
            **client.parameters(),
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": listener.address,
        }, cancelled, repeatable=False)
        if not response.ok:
            raise DriveError(DriveFailure.REJECTED)
        granted = response.json()
        if SCOPE not in str(granted.get("scope", "")).split():
            raise DriveError(DriveFailure.SCOPE_MISSING)
        refresh = granted.get("refresh_token")
        if not refresh or not isinstance(refresh, str):
            raise DriveError(DriveFailure.REJECTED)
        self._remember(workspace, granted)
        self._tokens.save(workspace, refresh)

    def access_token(self, workspace: str, cancelled: Cancelled, *, renew: bool = False) -> str:
        """Return an access token, or raise ACCESS_LOST when the user must connect again."""
        if not renew and self._access is not None:
            owner, token, expiry = self._access
            if owner == workspace and monotonic() < expiry:
                return token
        client = read_client(self._client_file)
        refresh = self._tokens.read(workspace)
        if refresh is None:
            raise DriveError(DriveFailure.ACCESS_LOST)
        response = self._request_token({
            **client.parameters(), "grant_type": "refresh_token", "refresh_token": refresh,
        }, cancelled, repeatable=True)
        if not response.ok:
            lost = response.error_code() == "invalid_grant"
            raise DriveError(DriveFailure.ACCESS_LOST if lost else DriveFailure.REJECTED)
        return self._remember(workspace, response.json())

    def revoke(self, workspace: str, cancelled: Cancelled) -> bool:
        token = self._tokens.read(workspace)
        if token is None:
            return False
        response = self._transport.retrying(lambda: self._transport.attempt(
            "POST", self._endpoints.revocation, cancelled,
            body=urlencode({"token": token}).encode(), headers=_FORM,
        ), cancelled)
        # A token that Google no longer knows gives no access either.
        if not response.ok and response.error_code() != "invalid_token":
            raise DriveError(DriveFailure.REJECTED)
        return True

    def forget(self, workspace: str) -> None:
        self._access = None
        self._tokens.delete(workspace)

    def _request_token(
        self, parameters: dict[str, str], cancelled: Cancelled, *, repeatable: bool,
    ) -> Response:
        return self._transport.retrying(lambda: self._transport.attempt(
            "POST", self._endpoints.token, cancelled,
            body=urlencode(parameters).encode(), headers=_FORM, repeatable=repeatable,
        ), cancelled)

    def _remember(self, workspace: str, granted: dict) -> str:
        token, lifetime = granted.get("access_token"), granted.get("expires_in")
        if not isinstance(token, str) or not isinstance(lifetime, int):
            raise DriveError(DriveFailure.UNEXPECTED)
        self._access = (workspace, token, monotonic() + lifetime - 60)
        return token
