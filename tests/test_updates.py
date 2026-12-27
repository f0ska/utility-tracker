"""The daily check, the offer and the record of updates, and what is read from GitHub."""
import json
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from adapters.updates import build_update_services
from adapters.updates.records import UpdateRecordFile
from adapters.updates.releases import GitHubReleases
from application.updates import (
    Build,
    InstallStage,
    Release,
    ReleaseAsset,
    UpdateError,
    UpdateFailure,
    UpdateRecord,
    Version,
)
from composition.update_session import UpdateSession
from presentation.updates import UpdateCommand, update_commands, update_strip_message
from tests.update_fake import MemoryInstaller, MemoryUpdates

RUNNING, NEWER = Version(1, 2, 3), Version(1, 10, 0)


class UpdateSessionTests(unittest.TestCase):
    def setUp(self):
        self.updates = MemoryUpdates()
        self.posted: Queue = Queue()

    def start(self, version: Version | None = RUNNING, **options) -> UpdateSession:
        """Begin a process as the desktop does once its window is shown."""
        session = UpdateSession(self.updates.services(version, **options), post=self.posted.put, copies=Path())
        self.addCleanup(session.close)
        self.tick(session)
        return session

    def tick(self, session):
        """Let the hourly timer pass and a check it starts finish."""
        requests = len(self.updates.requests)
        with self.assertNoLogs("utilitytracker", "WARNING"):
            session.check_when_due()
            if session._running:
                self.posted.get(timeout=10)()
        return len(self.updates.requests) - requests

    def check(self, session):
        session.check()
        self.assertTrue(session.status.checking)
        self.posted.get(timeout=10)()

    def test_only_a_greater_version_is_offered(self):
        for found, offered in (
            (NEWER, True), (Version(1, 2, 4), True), (Version(2, 0, 0), True),
            (RUNNING, False), (Version(1, 2, 2), False), (Version(0, 99, 99), False), (None, False),
        ):
            with self.subTest(found=found):
                self.updates = MemoryUpdates(found)
                session = self.start()
                self.assertEqual(found if offered else None, session.status.offer)
                self.assertFalse(session.status.up_to_date)
                self.check(session)
                self.assertEqual(found if offered else None, session.status.offer)
                self.assertEqual(not offered, session.status.up_to_date)

    def test_window_open_for_days_asks_once_a_day(self):
        session = self.start()
        self.assertEqual(1, len(self.updates.requests))
        asked = []
        for hour in range(1, 73):
            self.updates.pass_time(hours=1)
            if self.tick(session):
                asked.append(hour)
        self.assertEqual([24, 48, 72], asked)

    def test_failed_check_is_quiet_and_not_repeated_by_a_restart_of_that_day(self):
        self.updates.failure = UpdateFailure.NETWORK
        session = self.start()
        self.assertEqual((None, None, False), (
            session.status.offer, session.status.failure, session.status.checking,
        ))
        self.updates.pass_time(hours=23)
        restarted = self.start()
        self.assertEqual(1, len(self.updates.requests))
        self.check(restarted)
        self.assertEqual(UpdateFailure.NETWORK, restarted.status.failure)
        self.updates.failure, self.updates.latest_release = None, NEWER
        self.updates.pass_time(hours=24)
        self.assertEqual(1, self.tick(restarted))
        self.assertEqual((NEWER, None), (restarted.status.offer, restarted.status.failure))

    def test_clock_set_back_makes_a_check_due_once(self):
        session = self.start()
        self.updates.pass_time(days=-30)
        self.assertEqual([1, 0], [self.tick(session), self.tick(session)])

    def test_failed_write_does_not_repeat_the_request_in_the_same_process(self):
        self.updates.latest_release = NEWER
        self.updates.record = UpdateRecord(self.updates.now)
        self.updates.pass_time(days=-30)
        self.updates.write_failure = PermissionError("read-only")
        session = self.start()
        self.assertEqual(NEWER, session.status.offer)
        self.updates.pass_time(hours=1)
        self.assertEqual(0, self.tick(session))
        self.assertEqual(NEWER, session.status.offer)
        self.updates.pass_time(hours=23)
        self.assertEqual(1, self.tick(session))

    def test_known_offer_returns_without_a_request_until_the_program_catches_up(self):
        self.updates.latest_release = NEWER
        self.start()
        self.updates.pass_time(hours=2)
        self.updates.failure = UpdateFailure.NETWORK
        self.assertEqual(NEWER, self.start().status.offer)
        self.assertIsNone(self.start(NEWER).status.offer)
        self.assertEqual(1, len(self.updates.requests))
        # A failed check keeps the offer, and a successful one that finds nothing withdraws it.
        self.updates.pass_time(hours=24)
        self.assertEqual(NEWER, self.start().status.offer)
        self.updates.failure, self.updates.latest_release = None, None
        self.updates.pass_time(hours=24)
        self.assertIsNone(self.start().status.offer)
        self.assertIsNone(self.updates.record.found)

    def test_open_window_takes_over_the_check_of_another_one(self):
        first = self.start()
        self.updates.pass_time(hours=24)
        self.updates.latest_release = NEWER
        self.start()
        self.assertEqual(0, self.tick(first))
        self.assertEqual(NEWER, first.status.offer)

    def test_window_started_during_the_check_of_another_one_takes_over_its_result(self):
        self.updates.latest_release = NEWER
        self.updates.answer.clear()
        first = UpdateSession(self.updates.services(), post=self.posted.put, copies=Path())
        first.check_when_due()
        second = self.start()
        self.assertIsNone(second.status.offer)
        self.updates.answer.set()
        self.posted.get(timeout=10)()
        self.updates.pass_time(hours=1)
        self.assertEqual(0, self.tick(second))
        self.assertEqual((NEWER, 1), (second.status.offer, len(self.updates.requests)))

    def test_result_that_was_not_written_stays_known_to_its_window(self):
        self.updates.latest_release = NEWER
        self.updates.answer.clear()
        session = UpdateSession(self.updates.services(), post=self.posted.put, copies=Path())
        session.check_when_due()
        self.updates.write_failure = PermissionError("read-only")
        self.updates.answer.set()
        self.posted.get(timeout=10)()
        self.updates.pass_time(hours=1)
        self.assertEqual(0, self.tick(session))
        self.assertEqual(NEWER, session.status.offer)

    def test_builds_that_are_not_updated_send_no_request_and_keep_no_record(self):
        self.updates.record = UpdateRecord(None, NEWER)
        for packaged, version in ((False, None), (False, RUNNING), (True, None)):
            with self.subTest(packaged=packaged, version=version):
                session = self.start(version, packaged=packaged)
                session.check()
                self.assertEqual((None, False), (session.status.offer, session.status.checking))
        self.assertEqual([], self.updates.requests)
        self.assertEqual(UpdateRecord(None, NEWER), self.updates.record)

    def test_command_joins_a_running_quiet_check(self):
        self.updates.answer.clear()
        session = UpdateSession(self.updates.services(), post=self.posted.put, copies=Path())
        session.check_when_due()
        session.check()
        self.assertTrue(session.status.checking)
        self.updates.answer.set()
        self.posted.get(timeout=10)()
        self.assertTrue(session.status.up_to_date)
        self.assertEqual(1, len(self.updates.requests))

    def prepare(self, session, installer):
        """Let a running download report its progress and finish."""
        self.posted.get(timeout=10)()
        self.assertEqual((InstallStage.DOWNLOADING, 42), (session.status.stage, session.status.progress))
        installer.answer.set()
        self.posted.get(timeout=10)()

    def test_shown_version_is_prepared_although_a_newer_one_appears(self):
        installer = MemoryInstaller()
        self.updates.latest_release = NEWER
        session = self.start(installer=installer)
        # A quiet check that finds a newer release is still running when the user gives the command.
        self.updates.latest_release = Version(2, 0, 0)
        self.updates.pass_time(hours=24)
        self.updates.answer.clear()
        session.check_when_due()
        session.install()
        session.install()
        self.assertEqual((InstallStage.DOWNLOADING, []), (session.status.stage, installer.versions))
        self.updates.answer.set()
        self.posted.get(timeout=10)()
        self.prepare(session, installer)
        self.assertEqual((InstallStage.PREPARED, NEWER), (session.status.stage, session.status.installing))
        self.assertEqual([NEWER], installer.versions)
        # The program may stay open for days with a prepared version.
        self.updates.pass_time(hours=24)
        self.assertEqual(1, self.tick(session))
        self.assertEqual((InstallStage.PREPARED, NEWER), (session.status.stage, session.status.installing))

    def test_failed_preparation_can_be_repeated_and_belongs_to_its_offer(self):
        installer = MemoryInstaller()
        self.updates.latest_release = NEWER
        session = self.start(installer=installer)
        for failure in (UpdateFailure.WITHDRAWN, UpdateFailure.STORAGE):
            installer.failure = failure
            installer.answer.clear()
            session.install()
            self.assertIsNone(session.status.install_failure)
            self.prepare(session, installer)
            self.assertEqual((None, NEWER, failure), (
                session.status.stage, session.status.offer, session.status.install_failure,
            ))
        self.updates.latest_release = Version(2, 0, 0)
        self.updates.pass_time(hours=24)
        self.tick(session)
        self.assertEqual((Version(2, 0, 0), None), (session.status.offer, session.status.install_failure))

    def test_failure_names_the_version_that_was_prepared(self):
        """A check that is still running at the command changes the offer before the preparation."""
        for found, commands in (
            (Version(2, 0, 0), (UpdateCommand.INSTALL, UpdateCommand.RELEASE_PAGE)), (None, ()),
            (NEWER, (UpdateCommand.RETRY, UpdateCommand.RELEASE_PAGE)),
        ):
            with self.subTest(found=found):
                installer = MemoryInstaller()
                installer.failure = UpdateFailure.WITHDRAWN
                self.updates = MemoryUpdates(NEWER)
                session = self.start(installer=installer)
                self.updates.latest_release = found
                self.updates.pass_time(hours=24)
                self.updates.answer.clear()
                session.check_when_due()
                session.install()
                self.updates.answer.set()
                self.posted.get(timeout=10)()
                self.prepare(session, installer)
                failure = "Не вдалося підготувати версію 1.10.0. Цього випуску більше немає на GitHub."
                offer = " Доступна версія 2.0.0." if found == Version(2, 0, 0) else ""
                self.assertEqual(failure + offer, update_strip_message(session.status))
                self.assertEqual(commands, update_commands(session.status))

    def test_closing_drops_a_running_download_and_a_prepared_version(self):
        for prepared in (False, True):
            with self.subTest(prepared=prepared):
                installer = MemoryInstaller()
                self.updates = MemoryUpdates(NEWER)
                session = self.start(installer=installer)
                session.install()
                if prepared:
                    self.prepare(session, installer)
                else:
                    self.posted.get(timeout=10)()
                session.close()
                self.assertEqual(1, installer.discarded)
                self.assertTrue(self.posted.empty())
                self.assertEqual(NEWER, self.start().status.offer)

    def test_result_after_closing_is_dropped(self):
        self.updates.latest_release = NEWER
        session = UpdateSession(self.updates.services(), post=self.posted.put, copies=Path())
        session.check_when_due()
        result = self.posted.get(timeout=10)
        session.close()
        result()
        self.assertIsNone(session.status.offer)
        self.assertIsNone(self.updates.record.found)


class UpdateRecordFileTests(unittest.TestCase):
    def test_record_survives_a_restart_and_an_unreadable_one_counts_as_absent(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "state/updates.json"
            file = UpdateRecordFile(path)
            self.assertEqual(UpdateRecord(), file.read())
            now = MemoryUpdates().now
            for record in (UpdateRecord(now, NEWER), UpdateRecord(now, None)):
                file.write(record)
                self.assertEqual(record, UpdateRecordFile(path).read())
            with patch("adapters.updates.records.os.replace", side_effect=PermissionError), \
                    self.assertRaises(OSError):
                file.write(UpdateRecord(now, NEWER))
            self.assertEqual(UpdateRecord(now, None), file.read())
            self.assertEqual([path], list(path.parent.iterdir()))
            time = now.isoformat()
            for content in (
                "", "[]", "{", "\udcff", '{"last_check": null}', '{"last_check": 5, "found": null}',
                json.dumps({"last_check": time[:19], "found": None}),
                json.dumps({"last_check": time, "found": "1.2"}), json.dumps({"last_check": time, "found": 12}),
            ):
                with self.subTest(content=content):
                    path.write_bytes(content.encode("utf-8", "surrogateescape"))
                    self.assertEqual(UpdateRecord(), file.read())


class GitHubReleasesTests(unittest.TestCase):
    @contextmanager
    def server(self, status, body, *, length=None):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, dict(self.headers)))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body) if length is None else length))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/releases", requests
        finally:
            server.shutdown()
            server.server_close()

    def test_only_an_exact_version_tag_is_a_release(self):
        for tag, expected in (
            ("v1.10.0", NEWER), ("v0.0.1", Version(0, 0, 1)), ("1.10.0", None), ("v1.10", None),
            ("v1.10.0-rc1", None), ("v1.10.0.1", None), ("v01.10.0", None), ("v1.10.0\n", None),
            ("V1.10.0", None), ("vv1.10.0", None), ("v1.10.\u0660", None), ("v" + "9" * 5000 + ".0.0", None), ("", None),
        ):
            body = json.dumps({"tag_name": tag, "assets": []}).encode()
            with self.subTest(tag=tag[:20]), self.server(200, body) as (address, requests):
                self.assertEqual(expected, GitHubReleases(address, timeout=5).latest())
                (path, headers), = requests
                self.assertEqual(("/releases/latest", "UtilityTracker"), (path, headers["User-Agent"]))

    def test_absent_release_is_no_version_and_failures_are_named(self):
        with self.server(404, b'{"message": "Not Found"}') as (address, _requests):
            self.assertIsNone(GitHubReleases(address, timeout=5).latest())
        for status, body, length, reason in (
            (403, b"{}", None, UpdateFailure.SERVICE_BUSY), (429, b"{}", None, UpdateFailure.SERVICE_BUSY),
            (503, b"", None, UpdateFailure.SERVICE_BUSY), (400, b"{}", None, UpdateFailure.UNEXPECTED),
            (200, b"<html>", None, UpdateFailure.UNEXPECTED), (200, b"[]", None, UpdateFailure.UNEXPECTED),
            (200, b"{}", None, UpdateFailure.UNEXPECTED),
            (200, b'{"tag_name": null}', None, UpdateFailure.UNEXPECTED),
            (200, b'{"tag_name"', 500, UpdateFailure.NETWORK),
        ):
            with self.subTest(status=status, body=body), self.server(status, body, length=length) as (address, _), \
                    self.assertRaises(UpdateError) as raised:
                GitHubReleases(address, timeout=5).latest()
            self.assertEqual(reason, raised.exception.reason)
        # The last server has stopped, so nothing listens at its address.
        with self.assertRaises(UpdateError) as raised:
            GitHubReleases(address, timeout=5).latest()
        self.assertEqual(UpdateFailure.NETWORK, raised.exception.reason)

    def test_shown_version_is_read_with_the_files_that_can_be_verified(self):
        digest = "ab" * 32
        asset = {"name": "app", "size": 5, "digest": f"sha256:{digest}", "browser_download_url": "https://host/app"}
        content = {"tag_name": "v1.10.0", "draft": False, "prerelease": False, "assets": [
            asset, asset | {"name": "old", "digest": None}, asset | {"name": "short", "digest": "sha256:ab"},
            asset | {"name": "empty", "size": 0},
        ]}
        with self.server(200, json.dumps(content).encode()) as (address, requests):
            release = GitHubReleases(address, timeout=5).release(NEWER)
        self.assertEqual("/releases/tags/v1.10.0", requests[0][0])
        self.assertEqual(Release(NEWER, (ReleaseAsset("app", 5, digest, "https://host/app"),)), release)
        with self.assertRaises(UpdateError):
            release.asset("old")
        for status, changes, reason in (
            (404, {}, UpdateFailure.WITHDRAWN), (200, {"draft": True}, UpdateFailure.WITHDRAWN),
            (200, {"prerelease": True}, UpdateFailure.WITHDRAWN), (200, {"tag_name": "v1.11.0"}, UpdateFailure.UNEXPECTED),
            (200, {"assets": None}, UpdateFailure.UNEXPECTED), (200, {"assets": [{}]}, UpdateFailure.UNEXPECTED),
            (503, {}, UpdateFailure.SERVICE_BUSY),
        ):
            with self.subTest(status=status, changes=changes), \
                    self.server(status, json.dumps(content | changes).encode()) as (address, _requests), \
                    self.assertRaises(UpdateError) as raised:
                GitHubReleases(address, timeout=5).release(NEWER)
            self.assertEqual(reason, raised.exception.reason)


class BuildIdentityTests(unittest.TestCase):
    def test_build_is_described_by_its_package(self):
        with TemporaryDirectory() as directory:
            version = Path(directory) / "VERSION"
            self.assertEqual(Build(False, None), build_update_services().build)
            with patch("sys.frozen", True, create=True), patch("sys._MEIPASS", directory, create=True):
                self.assertEqual(Build(True, None), build_update_services().build)
                for content, expected in ((b"1.2.3\n", RUNNING), (b"v1.2.3\n", None), (b"\xff", None)):
                    with self.subTest(content=content):
                        version.write_bytes(content)
                        self.assertEqual(Build(True, expected), build_update_services().build)


if __name__ == "__main__":
    unittest.main()
