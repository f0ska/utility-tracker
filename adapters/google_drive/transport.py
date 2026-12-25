"""HTTP requests to Google with closed failure reasons and cancellable retries."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.message import Message
from http.client import HTTPException, HTTPResponse, IncompleteRead
from io import BytesIO
from random import uniform
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from application.drive_copies import Cancelled, DriveError, DriveFailure

_RATE_LIMITS = {"rateLimitExceeded", "userRateLimitExceeded", "sharingRateLimitExceeded"}


@dataclass(frozen=True)
class Endpoints:
    authorization: str
    token: str
    revocation: str
    files: str
    uploads: str


GOOGLE = Endpoints(
    authorization="https://accounts.google.com/o/oauth2/v2/auth",
    token="https://oauth2.googleapis.com/token",
    revocation="https://oauth2.googleapis.com/revoke",
    files="https://www.googleapis.com/drive/v3/files",
    uploads="https://www.googleapis.com/upload/drive/v3/files",
)


class Interrupted(Exception):
    """One attempt failed for a passing reason; repeatable tells whether to try again."""

    def __init__(self, reason: DriveFailure, *, repeatable: bool):
        super().__init__(reason.value)
        self.reason = reason
        self.repeatable = repeatable


@dataclass(frozen=True)
class Response:
    """A response whose representation shows only the status."""

    status: int
    headers: Message = field(repr=False)
    body: bytes = field(repr=False)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> dict:
        try:
            data = json.loads(self.body)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        raise DriveError(DriveFailure.UNEXPECTED)

    def error_code(self) -> str | None:
        """Return Google's error code from an OAuth or a Drive error response."""
        try:
            error = json.loads(self.body)["error"]
            return error if isinstance(error, str) else error["errors"][0]["reason"]
        except (ValueError, LookupError, TypeError):
            return None


class _NoRedirects(HTTPRedirectHandler):
    """Redirected requests would carry the bearer token to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Body(BytesIO):
    """Upload in blocks, so the socket timeout and cancellation apply to each."""

    def __init__(self, content: bytes, cancelled: Cancelled):
        super().__init__(content)
        self._cancelled = cancelled

    def read(self, size: int | None = -1, /) -> bytes:
        check_cancelled(self._cancelled)
        return super().read(size)


def check_cancelled(cancelled: Cancelled) -> None:
    if cancelled():
        raise DriveError(DriveFailure.CANCELLED)


def _read(reply: HTTPResponse, cancelled: Cancelled) -> bytes:
    """Read a whole body in blocks, so that cancellation does not wait for its end."""
    content = bytearray()
    while block := reply.read(64 * 1024):
        check_cancelled(cancelled)
        content += block
    # A read with a size reports no error when the connection closes too early.
    if reply.length:
        raise IncompleteRead(bytes(), reply.length)
    return bytes(content)


class Transport:
    def __init__(
        self, *, timeout: float = 30, retry_delays: tuple[float, ...] = (1, 2, 4),
    ):
        self._timeout = timeout
        self._retry_delays = retry_delays
        self._opener = build_opener(_NoRedirects)

    def attempt(
        self, method: str, url: str, cancelled: Cancelled, *, body: bytes | None = None,
        headers: Mapping[str, str] | None = None, repeatable: bool = True,
    ) -> Response:
        """Send one request.

        repeatable tells whether a request with an unknown outcome may be sent again;
        a request refused because of a rate limit always may.
        """
        check_cancelled(cancelled)
        content = _Body(body, cancelled) if body is not None else None
        request = Request(url, data=content, headers=dict(headers or {}), method=method)
        if body is not None:
            request.add_header("Content-Length", str(len(body)))
        response = self._send(request, cancelled)
        if response is None:
            raise Interrupted(DriveFailure.NETWORK, repeatable=repeatable)
        if response.status == 429 or (
            response.status == 403 and response.error_code() in _RATE_LIMITS
        ):
            raise Interrupted(DriveFailure.GOOGLE_BUSY, repeatable=True)
        if response.status >= 500:
            raise Interrupted(DriveFailure.GOOGLE_BUSY, repeatable=repeatable)
        return response

    def _send(self, request: Request, cancelled: Cancelled) -> Response | None:
        try:
            try:
                with self._opener.open(request, timeout=self._timeout) as reply:
                    return Response(reply.status, reply.headers, _read(reply, cancelled))
            except HTTPError as error:
                with error:
                    return Response(error.code, error.headers, error.read())
        except (OSError, HTTPException):
            return None

    def retrying[Result](self, operation: Callable[[], Result], cancelled: Cancelled) -> Result:
        """Run an operation built from attempts, repeating it after passing failures."""
        delays = iter(self._retry_delays)
        while True:
            try:
                return operation()
            except Interrupted as error:
                reason = error.reason
                delay = next(delays, None) if error.repeatable else None
            if delay is None:
                raise DriveError(reason)
            self._pause(delay * uniform(1, 1.5), cancelled)

    @staticmethod
    def _pause(seconds: float, cancelled: Cancelled) -> None:
        end = monotonic() + seconds
        while (remaining := end - monotonic()) > 0:
            check_cancelled(cancelled)
            sleep(min(remaining, 0.1))
