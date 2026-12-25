"""A local stand-in for Google's OAuth and Drive endpoints and the password store."""

import json
import re
from base64 import urlsafe_b64encode
from datetime import UTC, datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from adapters.google_drive.transport import Endpoints
from application.drive_copies import DriveError, DriveFailure

SCOPE = "https://www.googleapis.com/auth/drive.file"


class MemoryTokens:
    """A password store shared by the workflows that a test builds."""

    def __init__(self):
        self.tokens = {}
        self.available = True

    def _check(self):
        if not self.available:
            raise DriveError(DriveFailure.PASSWORD_STORE_UNAVAILABLE)

    def read(self, workspace):
        self._check()
        return self.tokens.get(workspace)

    def save(self, workspace, token):
        self._check()
        self.tokens[workspace] = token

    def delete(self, workspace):
        self._check()
        self.tokens.pop(workspace, None)


class FakeGoogle:
    """Serve one Google account; failures queues (path fragment, status, error) replies.

    A queued reply is used once, for the first request whose method and path match.
    Status 0 closes the connection after the request takes effect; a download is cut short.
    """

    page_size = 2

    def __init__(self):
        self.files = {}
        self.requests = []
        self.failures = []
        self.refresh_tokens = set()
        self.access_tokens = set()
        self.granted_scope = SCOPE
        self.clock = lambda: datetime.now(UTC)
        self._codes = {}
        self._sessions = {}
        self._numbers = count(1)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake._handle(self, body)

            do_GET = do_POST = do_PATCH = do_PUT = handle_request

            def log_message(self, format, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.endpoints = Endpoints(
            f"{self.url}/auth", f"{self.url}/token", f"{self.url}/revoke",
            f"{self.url}/files", f"{self.url}/upload",
        )
        Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()

    def number(self):
        return next(self._numbers)

    def approve(self, url, **changes):
        """Act as a browser whose user answered the consent page."""
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        code = f"code-{self.number()}"
        self._codes[code] = query
        answer = {"code": code, "state": query["state"], **changes}
        answer = {key: value for key, value in answer.items() if value is not None}
        try:
            with urlopen(f"{query['redirect_uri']}/?{urlencode(answer)}", timeout=5) as page:
                return page.status, page.read().decode()
        except HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def open_browser(self, url, **changes):
        Thread(target=self.approve, args=(url,), kwargs=changes, daemon=True).start()
        return True

    def add_copy(self, workspace, date, *, content=b"", trashed=False):
        """Add a copy as if a workspace had stored it earlier."""
        return self._store({"appProperties": {
            "utilitytrackerKind": "copy", "utilitytrackerWorkspace": workspace,
            "utilitytrackerDate": date.isoformat(),
        }}, content, trashed=trashed)

    def copies(self, workspace=None):
        """Return {date: content} of the untrashed copies."""
        return {
            file["appProperties"]["utilitytrackerDate"]: file["content"]
            for file in self.files.values()
            if not file["trashed"] and file["appProperties"]["utilitytrackerKind"] == "copy"
            and workspace in (None, file["appProperties"]["utilitytrackerWorkspace"])
        }

    def folders(self):
        return [key for key, file in self.files.items()
                if file["appProperties"]["utilitytrackerKind"] == "folder"]

    def _store(self, metadata, content, *, trashed=False):
        key = f"file-{self.number()}"
        self.files[key] = {
            "id": key, "trashed": trashed, "content": content, "modifiedTime": self._time(), **metadata,
        }
        return key

    def _time(self):
        return self.clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def _handle(self, handler, body):
        method, target = handler.command, urlsplit(handler.path)
        self.requests.append((method, target.path))
        failure = next((
            row for row in self.failures if row[0] == method and row[1] in target.path
        ), None)
        if failure is not None:
            self.failures.remove(failure)
            _method, _path, status, error = failure
            if status:
                self._reply(handler, status, error)
                return
        status, headers, answer = self._answer(handler, method, target, body)
        if failure is not None:
            handler.close_connection = True
            if isinstance(answer, bytes):
                handler.send_response(status)
                handler.send_header("Content-Length", str(len(answer)))
                handler.end_headers()
                handler.wfile.write(answer[:len(answer) // 2])
            return
        self._reply(handler, status, answer, headers)

    @staticmethod
    def _reply(handler, status, answer, headers=()):
        content = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        handler.send_response(status)
        for name, value in headers:
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(content)))
        handler.end_headers()
        handler.wfile.write(content)

    def _answer(self, handler, method, target, body):
        if target.path in ("/token", "/revoke"):
            form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
            return self._token(form) if target.path == "/token" else self._revoke(form)
        if handler.headers.get("Authorization", "").removeprefix("Bearer ") not in self.access_tokens:
            return 401, (), drive_error("authError")
        query = {key: values[0] for key, values in parse_qs(target.query).items()}
        key = target.path.rpartition("/")[2]
        if method == "GET" and target.path != "/files":
            file = self.files.get(key)
            if file is None or query != {"alt": "media"}:
                return 404, (), drive_error("notFound")
            return 200, (), file["content"]
        if method == "GET":
            return 200, (), self._page(query)
        if target.path.startswith("/files"):
            metadata = json.loads(body)
            if method == "POST":
                return 200, (), {"id": self._store(metadata, b"")}
            self.files[key].update(metadata)
            return 200, (), {"id": key}
        if method != "PUT":
            session = f"session-{self.number()}"
            size = int(handler.headers["X-Upload-Content-Length"])
            self._sessions[session] = (key if method == "PATCH" else None, json.loads(body), size)
            return 200, (("Location", f"{self.url}/upload/{session}"),), {}
        existing, metadata, size = self._sessions.pop(key)
        if len(body) != size:
            return 400, (), drive_error("badRequest")
        if existing is None:
            return 200, (), {"id": self._store(metadata, body)}
        self.files[existing].update(metadata, content=body, modifiedTime=self._time())
        return 200, (), {"id": existing}

    def _token(self, form):
        granted = {}
        if form["grant_type"] == "authorization_code":
            query = self._codes.pop(form["code"], None)
            digest = sha256(form["code_verifier"].encode()).digest()
            challenge = urlsafe_b64encode(digest).rstrip(b"=").decode()
            if (
                query is None or challenge != query["code_challenge"]
                or form["redirect_uri"] != query["redirect_uri"] or query["scope"] != SCOPE
            ):
                return 400, (), {"error": "invalid_grant"}
            granted["refresh_token"] = f"refresh-{self.number()}"
            self.refresh_tokens.add(granted["refresh_token"])
        elif form["refresh_token"] not in self.refresh_tokens:
            return 400, (), {"error": "invalid_grant"}
        access = f"access-{self.number()}"
        self.access_tokens.add(access)
        return 200, (), {
            **granted, "access_token": access, "expires_in": 3600, "scope": self.granted_scope,
        }

    def _revoke(self, form):
        if form["token"] not in self.refresh_tokens:
            return 400, (), {"error": "invalid_token"}
        self.revoke_access()
        return 200, (), {}

    def revoke_access(self):
        """Forget every token of the account, as Google does for one project."""
        self.refresh_tokens.clear()
        self.access_tokens.clear()

    def _page(self, query):
        match = re.fullmatch(
            r"appProperties has \{ key='(\w+)' and value='(\w+)' \}( and trashed=false)?", query["q"],
        )
        assert match is not None, query["q"]
        name, value, untrashed = match.groups()
        fields = re.fullmatch(r"nextPageToken,files\(([\w,]+)\)", query["fields"])
        assert fields is not None, query["fields"]
        found = [
            {
                key: field for key, field in {
                    **file, "size": str(len(file["content"])),
                    "sha256Checksum": sha256(file["content"]).hexdigest(),
                }.items() if key in fields[1].split(",")
            }
            for file in self.files.values()
            if file["appProperties"].get(name) == value and not (untrashed and file["trashed"])
        ]
        start = int(query.get("pageToken", 0))
        page: dict[str, object] = {"files": found[start:start + self.page_size]}
        if start + self.page_size < len(found):
            page["nextPageToken"] = str(start + self.page_size)
        return page


def drive_error(reason):
    return {"error": {"errors": [{"reason": reason}]}}
