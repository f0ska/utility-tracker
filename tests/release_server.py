"""A local server with releases in the form of the GitHub API and their files."""
import json
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

ASSET_NAME = "UtilityTracker-x86_64.AppImage"


class ReleaseServer:
    """Published versions and the content of their AppImage; the last published one is the latest."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.changes: dict = {}
        self.sent: bytes | None = None
        # The second half of a file waits here.
        self.answer = Event()
        self.answer.set()
        self.address = ""

    def publish(self, version: str, content: bytes) -> None:
        self.files.pop(version, None)
        self.files[version] = content

    def release(self, version: str) -> dict:
        content = self.files[version]
        return {"tag_name": f"v{version}", "draft": False, "prerelease": False, "assets": [{
            "name": ASSET_NAME, "size": len(content), "digest": f"sha256:{sha256(content).hexdigest()}",
            "browser_download_url": f"{self.address}/files/{version}",
        } | self.changes]}

    def reply(self, path: str) -> bytes | None:
        kind, _, version = path.rpartition("/")
        if path.endswith("/releases/latest"):
            return json.dumps(self.release(list(self.files)[-1])).encode() if self.files else None
        if kind.endswith("/tags"):
            version = version.removeprefix("v")
            return json.dumps(self.release(version)).encode() if version in self.files else None
        return self.files.get(version)

    @contextmanager
    def running(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = owner.reply(self.path)
                self.send_response(404 if body is None else 200)
                if body is not None and self.path.startswith("/files/"):
                    body = body if owner.sent is None else owner.sent
                    half = len(body) // 2
                    self.end_headers()
                    self.wfile.write(body[:half])
                    self.wfile.flush()
                    owner.answer.wait(30)
                    body = body[half:]
                else:
                    self.end_headers()
                try:
                    self.wfile.write(body or b"")
                except OSError:
                    pass  # The program has closed the connection.

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.address = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            yield self
        finally:
            self.answer.set()
            server.shutdown()
            server.server_close()

    @property
    def releases(self) -> str:
        return f"{self.address}/releases"
