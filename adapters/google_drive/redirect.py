"""One-shot loopback listener for Google's redirect after the consent page."""

import secrets
from http.server import BaseHTTPRequestHandler
from queue import Empty, SimpleQueue
from socketserver import ThreadingTCPServer
from time import monotonic
from typing import Self
from urllib.parse import parse_qs, urlsplit

from application.drive_copies import Cancelled, DriveError, DriveFailure

from .transport import check_cancelled

_PAGE = """<!DOCTYPE html>
<html lang="uk"><meta charset="utf-8"><title>Комуналка</title>
<p>Поверніться до програми «Комуналка», щоб побачити результат. Цю сторінку можна закрити.</p>
</html>
""".encode()


class _Server(ThreadingTCPServer):
    """Each browser connection has its own thread, so an idle one delays nothing."""

    daemon_threads = True
    timeout = 0.2

    def handle_error(self, request, client_address) -> None:
        """Print nothing: the default traceback goes to stderr."""


class RedirectListener:
    def __init__(self):
        self.state = secrets.token_urlsafe(32)
        self._answers: SimpleQueue[str | DriveFailure] = SimpleQueue()
        self._server = _Server(("127.0.0.1", 0), self._handler())
        self.address = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exception) -> None:
        self._server.server_close()

    def wait(self, timeout: float, cancelled: Cancelled) -> str:
        """Return the authorization code from the first redirect with this state."""
        deadline = monotonic() + timeout
        while True:
            check_cancelled(cancelled)
            if monotonic() >= deadline:
                raise DriveError(DriveFailure.TIMED_OUT)
            self._server.handle_request()
            try:
                answer = self._answers.get_nowait()
            except Empty:
                continue
            if isinstance(answer, DriveFailure):
                raise DriveError(answer)
            return answer

    def _answer(self, target: str) -> str | DriveFailure | None:
        query = parse_qs(urlsplit(target).query)
        state = query.get("state", [""])[0]
        if not secrets.compare_digest(state.encode(), self.state.encode()):
            return None
        if "error" in query:
            denied = query["error"][0] == "access_denied"
            return DriveFailure.ACCESS_DENIED if denied else DriveFailure.REJECTED
        return query.get("code", [None])[0]

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        listener = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def do_GET(self) -> None:
                answer = listener._answer(self.path)
                try:
                    self.send_response(200 if answer is not None else 400)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(_PAGE)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                    self.wfile.write(_PAGE)
                finally:
                    if answer is not None:
                        listener._answers.put(answer)

            def log_message(self, format: str, *args: object) -> None:
                """Log nothing: the request line holds the authorization code."""

        return Handler
