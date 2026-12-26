import json
import logging
import os
import socket
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from adapters.google_drive import build_drive_workflow
from adapters.google_drive.tokens import SystemPasswordTokens
from adapters.google_drive.transport import Transport
from application.backups import BackupContent, BackupEntry, BackupView
from application.drive_copies import (
    DriveActivity,
    DriveConnection,
    DriveError,
    DriveFailure,
    DriveProblem,
    copy_rows,
)
from presentation.drive_copies import (
    copy_marks,
    drive_last_success_message,
    drive_problem_message,
)
from tests.google_drive_fake import FakeGoogle, MemoryTokens, drive_error

KYIV = ZoneInfo("Europe/Kyiv")


def day(month, number=1):
    return datetime(2026, month, number, 9, 30, tzinfo=KYIV)


class DriveFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.google = FakeGoogle()
        self.addCleanup(self.google.close)
        self.tokens = MemoryTokens()
        self.now = day(6, 20)
        self.google.clock = lambda: self.now
        self.client_file = self.root / "google-client.json"
        self.client_file.write_text(json.dumps({"installed": {
            "client_id": "client", "client_secret": "SENTINEL-client",
            "token_uri": "https://attacker.invalid/token",
        }}))
        self.state_file = self.root / "state" / "google-drive.json"
        self.drive = self.build()

    def build(self, state_file=None, **options):
        options = {"transport": Transport(timeout=5, retry_delays=(0, 0)), **options}
        return build_drive_workflow(
            client_file=self.client_file, state_file=state_file or self.state_file,
            tokens=self.tokens, endpoints=self.google.endpoints, clock=lambda: self.now, **options,
        )

    def fails(self, reason, operation, *arguments):
        with self.assertRaises(DriveError) as raised:
            operation(*arguments)
        self.assertEqual(reason, raised.exception.reason)
        self.assertIsNone(raised.exception.__context__)
        return raised.exception

    def workspace(self, state_file=None):
        return json.loads((state_file or self.state_file).read_text())["workspace"]


class DriveConnectionTests(DriveFixture):
    def test_connect_stores_the_token_only_in_the_password_store(self):
        self.assertEqual(DriveConnection.NOT_CONNECTED, self.drive.view().connection)
        self.assertFalse(self.state_file.exists())
        pages = SimpleQueue()

        def browser(url):
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(["S256"], query["code_challenge_method"])
            self.assertEqual("127.0.0.1", urlsplit(query["redirect_uri"][0]).hostname)
            Thread(target=lambda: pages.put(self.google.approve(url)), daemon=True).start()
            return True

        self.drive.connect(browser)
        self.assertEqual(DriveConnection.CONNECTED, self.drive.view().connection)
        self.assertEqual({self.workspace()}, set(self.tokens.tokens))
        status, text = pages.get(timeout=5)
        self.assertEqual(200, status)
        self.assertIn("Поверніться до програми", text)

    def test_unsuccessful_consent_keeps_the_previous_status(self):
        def denied(url):
            return self.google.open_browser(url, code=None, error="access_denied")

        def scope_missing(url):
            self.google.granted_scope = "openid"
            return self.google.open_browser(url)

        cases = (
            (denied, DriveFailure.ACCESS_DENIED),
            (scope_missing, DriveFailure.SCOPE_MISSING),
            (lambda _url: False, DriveFailure.BROWSER_UNAVAILABLE),
        )
        for browser, reason in cases:
            with self.subTest(reason=reason):
                self.fails(reason, self.drive.connect, browser)
                self.assertEqual(DriveConnection.NOT_CONNECTED, self.drive.view().connection)
                self.assertEqual({}, self.tokens.tokens)

    def test_foreign_state_is_ignored_until_the_real_redirect(self):
        answers = []

        def browser(url):
            def visit():
                answers.append(self.google.approve(url, state="foreign")[0])
                answers.append(self.google.approve(url, state="foreign", code=None, error="access_denied")[0])
                self.google.approve(url)

            Thread(target=visit, daemon=True).start()
            return True

        self.drive.connect(browser)
        self.assertEqual([400, 400], answers)
        self.assertEqual(DriveConnection.CONNECTED, self.drive.view().connection)

    def test_cancellation_and_timeout_close_the_listener(self):
        addresses = []
        cancelled = Event()

        def browser(url):
            addresses.append(urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]))
            return True

        def browser_then_cancel(url):
            cancelled.set()
            return browser(url)

        self.fails(DriveFailure.CANCELLED, self.drive.connect, browser_then_cancel, cancelled.is_set)
        self.fails(
            DriveFailure.TIMED_OUT, self.build(authorization_timeout=0.05).connect, browser,
        )
        for address in addresses:
            with socket.socket() as client:
                self.assertNotEqual(0, client.connect_ex((address.hostname, address.port)))

    def test_unavailable_password_store_fails_before_the_browser_opens(self):
        self.tokens.available = False
        self.fails(
            DriveFailure.PASSWORD_STORE_UNAVAILABLE, self.drive.connect,
            lambda _url: self.fail("The browser was opened"),
        )
        with patch.dict(sys.modules, {"keyring.backends.SecretService": None}):
            self.fails(DriveFailure.PASSWORD_STORE_UNAVAILABLE, SystemPasswordTokens().read, "id")

    def test_tokens_are_kept_in_the_platform_store_by_workspace(self):
        passwords = {}

        class Keyring:
            def get_password(self, service, username):
                return passwords.get((service, username))

            def set_password(self, service, username, password):
                passwords[service, username] = password

            def delete_password(self, service, username):
                del passwords[service, username]

        def rejected(*_arguments):
            raise AssertionError("Another password backend was selected")

        secret_service = "keyring.backends.SecretService", "Keyring"
        credential_manager = "keyring.backends.Windows", "WinVaultKeyring"
        for platform, (chosen, backend), (other, unused) in (
            ("linux", secret_service, credential_manager),
            ("win32", credential_manager, secret_service),
        ):
            passwords.clear()
            tokens = SystemPasswordTokens()
            with self.subTest(platform=platform), patch.object(sys, "platform", platform), patch.dict(
                sys.modules, {
                    "keyring": SimpleNamespace(get_keyring=rejected),
                    chosen: SimpleNamespace(**{backend: Keyring}),
                    other: SimpleNamespace(**{unused: rejected}),
                },
            ):
                self.assertIsNone(tokens.read("here"))
                tokens.save("here", "first")
                tokens.save("other", "second")
                self.assertEqual(("first", "second"), (tokens.read("here"), tokens.read("other")))
                tokens.delete("here")
                tokens.delete("here")
                self.assertEqual((None, "second"), (tokens.read("here"), tokens.read("other")))
            self.assertEqual(
                {("io.github.f0ska.utilitytracker.google-drive", "other"): "second"}, passwords,
            )

    def test_missing_client_file_blocks_connecting_but_not_disconnecting(self):
        self.drive.connect(self.google.open_browser)
        self.client_file.write_text('{"web": {}}')
        view = self.drive.view()
        self.assertEqual(DriveFailure.CLIENT_UNAVAILABLE, view.unavailable)
        self.assertFalse(view.can_connect or view.can_copy)
        self.assertTrue(view.can_disconnect)
        self.assertTrue(self.drive.disconnect())
        self.fails(DriveFailure.CLIENT_UNAVAILABLE, self.drive.connect, self.google.open_browser)

    def test_package_uses_only_its_own_client_and_a_source_launch_the_file_of_the_user(self):
        bundle, config = self.root / "bundle", self.root / "config/utilitytracker"
        for directory in (bundle, config):
            directory.mkdir(parents=True)
        with patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_STATE_HOME": str(self.root / "state"),
        }), patch("paths.sys.platform", "linux"), patch("paths.sys._MEIPASS", str(bundle), create=True):
            for packaged, owner, other in ((False, config, bundle), (True, bundle, config)):
                with self.subTest(packaged=packaged), patch("paths.sys.frozen", packaged, create=True):
                    (other / "google-client.json").write_bytes(self.client_file.read_bytes())
                    self.assertEqual(DriveFailure.CLIENT_UNAVAILABLE, build_drive_workflow().view().unavailable)
                    (other / "google-client.json").rename(owner / "google-client.json")
                    view = build_drive_workflow().view()
                    self.assertIsNone(view.unavailable)
                    self.assertTrue(view.can_connect)
                    (owner / "google-client.json").unlink()

    def test_unreadable_state_is_reported_and_kept(self):
        self.state_file.parent.mkdir()
        for content in ("{", '{"workspace": null, "connection": "connected"}', "[]"):
            with self.subTest(content=content):
                self.state_file.write_text(content)
                self.assertEqual(DriveFailure.STATE_UNAVAILABLE, self.drive.view().unavailable)
                self.fails(DriveFailure.STATE_UNAVAILABLE, self.drive.connect, self.google.open_browser)
                self.assertEqual(content, self.state_file.read_text())

    def test_disconnect_revokes_and_keeps_the_workspace_id(self):
        self.drive.connect(self.google.open_browser)
        workspace = self.workspace()
        self.assertTrue(self.drive.disconnect())
        self.assertEqual(set(), self.google.refresh_tokens)
        self.assertEqual({}, self.tokens.tokens)
        self.assertEqual(DriveConnection.NOT_CONNECTED, self.drive.view().connection)
        self.drive.connect(self.google.open_browser)
        self.assertEqual(workspace, self.workspace())

    def test_disconnect_without_google_or_password_store(self):
        self.drive.connect(self.google.open_browser)
        self.google.failures = [("POST", "/revoke", 503, {})] * 3
        self.tokens.available = False
        self.fails(DriveFailure.PASSWORD_STORE_UNAVAILABLE, self.drive.disconnect)
        self.assertEqual(DriveConnection.CONNECTED, self.drive.view().connection)
        self.tokens.available = True
        self.assertFalse(self.drive.disconnect())
        self.assertEqual({}, self.tokens.tokens)
        self.assertEqual(1, len(self.google.refresh_tokens))
        self.assertEqual(DriveConnection.NOT_CONNECTED, self.drive.view().connection)

    def test_state_directories_sharing_a_password_store_stay_separate(self):
        other_file = self.root / "other" / "google-drive.json"
        other = self.build(other_file)
        self.drive.connect(self.google.open_browser)
        self.assertEqual(DriveConnection.NOT_CONNECTED, other.view().connection)
        other.connect(self.google.open_browser)
        self.assertNotEqual(self.workspace(), self.workspace(other_file))
        self.assertEqual({self.workspace(), self.workspace(other_file)}, set(self.tokens.tokens))
        self.google.failures = [("POST", "/revoke", 0, {})] * 3
        other.disconnect()
        self.assertEqual({self.workspace()}, set(self.tokens.tokens))

    def test_secrets_reach_no_output(self):
        output, records = StringIO(), StringIO()
        handler = logging.StreamHandler(records)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, handler)
        app = logging.getLogger("utilitytracker.drive")
        app.addHandler(handler)
        self.addCleanup(app.removeHandler, handler)
        app_level = app.level
        app.setLevel(logging.DEBUG)
        self.addCleanup(app.setLevel, app_level)
        body = {"error": "SENTINEL-body", "access_token": "SENTINEL-access"}
        errors = []
        content = BackupContent(b"SENTINEL-database", self.now)
        with redirect_stderr(output), redirect_stdout(output):
            for failures in (
                [("POST", "/token", 400, body)], [("POST", "/token", 200, body)],
                [("POST", "/token", 302, body)],
            ):
                self.google.failures = failures
                with self.assertRaises(DriveError) as raised:
                    self.drive.connect(lambda url: self.google.open_browser(url, code="SENTINEL-code"))
                errors.append(raised.exception)
            self.drive.connect(self.google.open_browser)
            token, = self.tokens.tokens.values()
            for failures in (
                [("GET", "/files", 400, body)], [("GET", "/files", 200, ["SENTINEL-body"])],
                [("GET", "/files", 200, {"files": [{"id": 1, "appProperties": "SENTINEL-body"}, 3]})],
                [("PUT", "/upload", 400, body)], [("PUT", "/upload", 0, body)],
            ):
                self.google.failures = failures
                try:
                    self.drive.copy_now(content, 3)
                except DriveError as error:
                    errors.append(error)
        self.assertGreaterEqual(len(errors), 6)
        seen = output.getvalue() + records.getvalue() + self.state_file.read_text()
        for error in errors:
            self.assertIsNone(error.__context__)
            seen += repr(error) + str(error)
        self.assertEqual("", output.getvalue())
        self.assertIn("Google Drive operation failed", records.getvalue())
        for secret in ("SENTINEL", token, "code-", "access-", "session-"):
            self.assertNotIn(secret, seen)

    def test_every_failure_has_text(self):
        for reason in DriveFailure:
            self.assertTrue(drive_problem_message(DriveProblem(DriveActivity.CONNECTING, reason)))


class DriveCopyTests(DriveFixture):
    def setUp(self):
        super().setUp()
        self.drive.connect(self.google.open_browser)
        self.google.requests.clear()

    def entry(self, date, content=None):
        path = self.root / f"{date:%Y-%m-%d}.sqlite3"
        path.write_bytes(content if content is not None else f"local {date:%Y-%m}".encode())
        info = path.stat()
        return BackupEntry(path, date, info.st_size, (info.st_dev, info.st_ino))

    def backups(self, *entries, retention=3, enabled=True):
        return BackupView(enabled, retention, tuple(entries), ())

    def stored(self, workspace=None):
        copies = self.google.copies(workspace or self.workspace())
        return {date[:10]: content.decode() for date, content in copies.items()}

    def test_automatic_pass_catches_up_and_never_overwrites(self):
        self.google.clock = lambda: day(6, 19)
        self.google.add_copy(self.workspace(), day(4), content=b"april on Drive")
        backups = self.backups(self.entry(day(3)), self.entry(day(4)), self.entry(day(5)))
        self.drive.run_automatic(backups)
        expected = {
            "2026-03-01": "local 2026-03", "2026-04-01": "april on Drive",
            "2026-05-01": "local 2026-05",
        }
        self.assertEqual(expected, self.stored())
        self.assertEqual(self.now, self.drive.view().last_success)
        folder, = self.google.folders()
        self.assertEqual("Комуналка", self.google.files[folder]["name"])
        self.assertEqual(
            [[folder], [folder]],
            [file["parents"] for file in self.google.files.values() if "parents" in file],
        )
        self.google.requests.clear()
        self.drive.run_automatic(backups)
        self.assertEqual({"GET"}, {method for method, _path in self.google.requests})
        self.assertEqual(self.now, self.drive.view().last_success)
        self.drive.disconnect()
        self.drive.connect(self.google.open_browser)
        self.assertIsNone(self.drive.view().last_success)
        self.drive.run_automatic(backups)
        self.assertEqual(day(6, 19), self.drive.view().last_success)

    def test_automatic_pass_needs_a_schedule_and_a_connection(self):
        entry = self.entry(day(5))
        self.drive.run_automatic(self.backups(entry, enabled=False))
        self.drive.disconnect()
        self.google.requests.clear()
        self.drive.run_automatic(self.backups(entry))
        self.assertEqual([], self.google.requests)
        self.assertIsNone(self.drive.view().last_failure)

    def test_copy_now_replaces_only_the_current_month(self):
        workspace = self.workspace()
        may = self.google.add_copy(workspace, day(5), content=b"may")
        self.drive.copy_now(BackupContent(b"june first", day(6, 20)), 3)
        june = set(self.google.files) - {may, *self.google.folders()}
        self.drive.copy_now(BackupContent(b"june again", day(6, 21)), 3)
        self.assertEqual({"2026-05-01": "may", "2026-06-21": "june again"}, self.stored())
        self.assertEqual({may, *june, *self.google.folders()}, set(self.google.files))

    def test_retention_applies_to_both_kinds_of_copying(self):
        for month in (1, 2, 3):
            self.google.add_copy(self.workspace(), day(month))
        self.drive.run_automatic(self.backups(self.entry(day(1, 5)), self.entry(day(4)), retention=2))
        self.assertEqual({"2026-03-01", "2026-04-01"}, set(self.stored()))
        self.drive.run_automatic(self.backups(self.entry(day(2)), self.entry(day(4)), retention=2))
        self.assertEqual({"2026-03-01", "2026-04-01"}, set(self.stored()))
        self.drive.copy_now(BackupContent(b"june", day(6)), 2)
        self.assertEqual({"2026-04-01", "2026-06-01"}, set(self.stored()))
        self.assertEqual(3, sum(file["trashed"] for file in self.google.files.values()))

    def test_other_workspaces_are_untouched(self):
        for month in (1, 2, 5, 6):
            self.google.add_copy("another", day(month), content=b"foreign")
        before = self.stored("another")
        self.drive.run_automatic(self.backups())
        self.assertIsNone(self.drive.view().last_success)
        self.drive.run_automatic(self.backups(self.entry(day(5)), retention=1))
        self.drive.copy_now(BackupContent(b"june", day(6)), 1)
        self.assertEqual(before, self.stored("another"))
        self.assertEqual({"2026-06-01": "june"}, self.stored())

    def test_newest_of_several_copies_of_a_month_stays(self):
        workspace = self.workspace()
        for number in (3, 9, 1):
            self.google.add_copy(workspace, day(5, number))
        self.google.add_copy(workspace, day(5, 20), trashed=True)
        self.drive.run_automatic(self.backups())
        self.assertEqual({"2026-05-09"}, set(self.stored()))

    def test_incomplete_pass_trashes_nothing(self):
        workspace = self.workspace()
        for month in (1, 2):
            self.google.add_copy(workspace, day(month))
        march, april = self.entry(day(3)), self.entry(day(4))
        backups = self.backups(march, april, retention=2)
        self.google.failures = [("PUT", "/upload", 400, {})]
        self.fails(DriveFailure.REJECTED, self.drive.run_automatic, backups)
        self.assertEqual({"2026-01-01", "2026-02-01"}, set(self.stored()))
        failure = self.drive.view().last_failure
        assert failure is not None
        self.assertEqual((DriveFailure.REJECTED, self.now), (failure.reason, failure.time))
        self.assertIsNone(self.drive.view().last_success)

        march.path.unlink()
        replacement = self.root / "replacement"
        replacement.write_bytes(b"changed")
        replacement.replace(april.path)
        self.drive.run_automatic(backups)
        self.assertEqual({"2026-01-01", "2026-02-01"}, set(self.stored()))
        self.assertIsNone(self.drive.view().last_failure)

        self.drive.run_automatic(self.backups(self.entry(day(3)), self.entry(day(4)), retention=2))
        self.assertEqual({"2026-03-01", "2026-04-01"}, set(self.stored()))

    def test_unknown_outcome_of_a_create_is_left_to_the_next_pass(self):
        backups = self.backups(self.entry(day(5)))
        self.google.failures = [("PUT", "/upload", 0, {})]
        self.fails(DriveFailure.NETWORK, self.drive.run_automatic, backups)
        self.assertEqual(1, self.google.requests.count(("PUT", self.google.requests[-1][1])))
        self.now = day(6, 21)
        self.google.add_copy("another", day(5))
        self.drive.run_automatic(backups)
        self.assertEqual({"2026-05-01": "local 2026-05"}, self.stored())
        view = self.drive.view()
        self.assertIsNone(view.last_failure)
        self.assertEqual("Останнє копіювання: 20.06.2026 09:30.", drive_last_success_message(view))
        self.google.failures = [("PUT", "/upload", 0, {})]
        self.drive.copy_now(BackupContent(b"may again", day(5, 9)), 3)
        self.assertEqual({"2026-05-09": "may again"}, self.stored())

    def test_passing_failures_are_retried_and_then_recorded(self):
        content = BackupContent(b"june", self.now)
        self.google.failures = [
            ("GET", "/files", 503, {}), ("GET", "/files", 0, {}), ("POST", "/files", 429, {}),
            ("PUT", "/upload", 403, drive_error("userRateLimitExceeded")),
        ]
        self.drive.copy_now(content, 3)
        self.assertEqual({"2026-06-20": "june"}, self.stored())
        self.google.failures = [("GET", "/files", 503, {})] * 3
        self.fails(DriveFailure.GOOGLE_BUSY, self.drive.copy_now, content, 3)
        view = self.drive.view()
        assert view.last_failure is not None
        self.assertEqual(DriveFailure.GOOGLE_BUSY, view.last_failure.reason)
        self.assertEqual(self.now, view.last_success)

    def test_cancellation_changes_no_recorded_outcome(self):
        waiting = self.build(transport=Transport(retry_delays=(60,)))
        self.google.failures = [("GET", "/files", 503, {})]
        checks = iter([False] * 6)
        self.fails(
            DriveFailure.CANCELLED, waiting.copy_now, BackupContent(b"june", self.now), 3,
            lambda: next(checks, True),
        )
        self.assertIsNone(self.drive.view().last_failure)
        self.assertEqual({}, self.stored())

    def test_full_drive_is_reported_and_keeps_the_connection(self):
        self.google.failures = [("POST", "/upload", 403, drive_error("storageQuotaExceeded"))]
        self.fails(DriveFailure.DRIVE_FULL, self.drive.run_automatic, self.backups(self.entry(day(5))))
        view = self.drive.view()
        assert view.last_failure is not None
        self.assertEqual(DriveFailure.DRIVE_FULL, view.last_failure.reason)
        self.assertEqual(DriveConnection.CONNECTED, view.connection)

    def test_expired_access_token_is_renewed(self):
        self.google.access_tokens.clear()
        self.drive.copy_now(BackupContent(b"june", self.now), 3)
        self.assertEqual({"2026-06-20": "june"}, self.stored())

    def test_access_revoked_during_a_pass_requires_connecting_again(self):
        backups = self.backups(self.entry(day(4)), self.entry(day(5)))

        original = self.google._store

        def store_then_revoke(metadata, content, **options):
            key = original(metadata, content, **options)
            if content:
                self.google.revoke_access()
            return key

        with patch.object(self.google, "_store", store_then_revoke):
            self.fails(DriveFailure.ACCESS_LOST, self.drive.run_automatic, backups)
        self.assertEqual({"2026-05-01"}, set(self.stored()))
        view = self.drive.view()
        self.assertEqual(DriveConnection.CONNECT_AGAIN, view.connection)
        self.assertEqual(self.now, view.last_success)
        self.google.requests.clear()
        self.drive.run_automatic(backups)
        self.assertEqual([], self.google.requests)
        self.drive.connect(self.google.open_browser)
        self.assertIsNone(self.drive.view().last_failure)
        self.drive.run_automatic(backups)
        self.assertEqual({"2026-04-01", "2026-05-01"}, set(self.stored()))

    def test_token_missing_from_the_password_store_requires_connecting_again(self):
        self.tokens.tokens.clear()
        self.fails(DriveFailure.ACCESS_LOST, self.build().run_automatic, self.backups(self.entry(day(5))))
        self.assertEqual(DriveConnection.CONNECT_AGAIN, self.drive.view().connection)

    def test_large_copy_is_stored_whole(self):
        content = os.urandom(6 * 1024 * 1024)
        self.drive.run_automatic(self.backups(self.entry(day(5), content)))
        self.assertEqual([content], list(self.google.copies().values()))
        self.assertEqual(self.now, self.drive.view().last_success)

    def rows(self, backups):
        listing = self.drive.list_copies(backups)
        return [
            (f"{row.date:%Y-%m-%d}", row.size, copy_marks(row))
            for row in copy_rows(backups.monthly, listing)
        ]

    def test_list_combines_local_copies_with_those_of_every_workspace(self):
        here, drive, other = "На комп'ютері", "На Диску", "Інша інсталяція"
        self.google.add_copy("another", day(3), content=b"foreign")
        self.google.add_copy("another", day(5), content=b"local 2026-05")
        self.google.add_copy("another", day(2), content=b"trashed", trashed=True)
        backups = self.backups(self.entry(day(5)), self.entry(day(6), b"june"))
        self.drive.run_automatic(backups)
        self.assertEqual([
            ("2026-06-01", 4, (here, drive)),
            ("2026-05-01", 13, (here, drive)),
            ("2026-05-01", 13, (drive, other)),
            ("2026-03-01", 7, (drive, other)),
        ], self.rows(backups))

        self.drive.copy_now(BackupContent(b"june later", day(6, 20)), 3)
        self.assertEqual(
            [("2026-06-20", 10, (drive,)), ("2026-06-01", 4, (here,))], self.rows(backups)[:2],
        )
        backups.monthly[0].path.unlink()
        self.assertIn(("2026-05-01", 13, (here,)), self.rows(backups))
        self.assertIn(("2026-05-01", 13, (drive,)), self.rows(self.backups()))

    def test_equal_copies_share_a_row_only_within_a_month(self):
        backups = self.backups(self.entry(day(5), b"same"), self.entry(day(4), b"same"))
        for month in (4, 5):
            self.google.add_copy(self.workspace(), day(month), content=b"same")
        rows = copy_rows(backups.monthly, self.drive.list_copies(backups))
        self.assertEqual(
            [(day(5), day(5)), (day(4), day(4))],
            [(row.local.date, row.remote.date) for row in rows if row.local and row.remote],
        )
        backups = self.backups(self.entry(day(3), b"same"), self.entry(day(4, 9), b"same"))
        rows = copy_rows(backups.monthly, self.drive.list_copies(backups))
        self.assertEqual(
            [(None, day(5)), (day(4, 9), day(4)), (day(3), None)],
            [(row.local and row.local.date, row.remote and row.remote.date) for row in rows],
        )

    def test_download_returns_only_the_listed_content(self):
        content = os.urandom(200_000)
        key = self.google.add_copy("another", day(3), content=content)
        copy, = self.drive.list_copies(self.backups()).copies
        self.assertEqual(BackupContent(content, day(3)), self.drive.download(copy))

        self.google.failures = [("GET", key, 0, {})] * 3
        self.fails(DriveFailure.NETWORK, self.drive.download, copy)
        checks = iter([False] * 2)
        self.fails(DriveFailure.CANCELLED, self.drive.download, copy, lambda: next(checks, True))
        self.google.files[key]["content"] = b"changed"
        self.fails(DriveFailure.COPY_CHANGED, self.drive.download, copy)
        del self.google.files[key]
        self.fails(DriveFailure.COPY_CHANGED, self.drive.download, copy)
        view = self.drive.view()
        self.assertEqual((DriveConnection.CONNECTED, None), (view.connection, view.last_failure))

        self.google.revoke_access()
        self.fails(DriveFailure.ACCESS_LOST, self.drive.list_copies, self.backups())
        self.assertEqual(DriveConnection.CONNECT_AGAIN, self.drive.view().connection)
