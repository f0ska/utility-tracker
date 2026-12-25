"""Native GTK scenarios for copies on Google Drive."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from hashlib import sha256
from itertools import count
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from threading import enumerate as threads
from time import monotonic, sleep
from unittest.mock import patch

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gtk

from adapters.google_drive.retained import digest_retained, read_retained
from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from adapters.sqlite_backups import SQLiteBackups
from application.backups import BackupError
from application.desktop.household_workflow import kyiv_clock
from application.drive_copies import (
    DriveConnection,
    DriveCopy,
    DriveCopyFailure,
    DriveError,
    DriveFailure,
    DriveState,
    DriveWorkflow,
)
from composition import build_desktop_application
from composition.gtk_application import UtilityTrackerApp
from composition.launch import WorkspaceLaunch
from tests.gtk_form_style_conformance import settle
from tests.gtk_household_controls import GtkHouseholdControls, descendants
from tests.gtk_layout_polish_conformance import capture

CONNECT = "Підключити Google Диск"
COPY = "Скопіювати зараз"
DISCONNECT = "Відключити"
CANCEL = "Скасувати"
RESTORE = "Відновити з резервної копії"
NOW = kyiv_clock().replace(year=2026, month=6, day=20, hour=9, minute=30)


class MemoryDrive:
    """A Drive service whose steps a test can hold, fail and count."""

    def __init__(self, *, connected=True):
        self.state = DriveState(
            "here", DriveConnection.CONNECTED if connected else DriveConnection.NOT_CONNECTED,
        )
        self.client = True
        self.copies = {}
        self.failures = {}
        self.calls = []
        self.held = {}
        self._numbers = count()

    def hold(self, step):
        """Block a step until the returned event is set."""
        reached, release = Event(), Event()
        self.held[step] = (reached, release)
        return reached, release

    def _step(self, step, cancelled=lambda: False):
        self.calls.append(step)
        if step in self.held:
            reached, release = self.held[step]
            reached.set()
            while not release.wait(0.01):
                if cancelled():
                    raise DriveError(DriveFailure.CANCELLED)
            del self.held[step]
        if step in self.failures:
            raise DriveError(self.failures.pop(step))

    def add(self, workspace, date, content):
        key = f"copy-{next(self._numbers)}"
        self.copies[key] = (
            DriveCopy(key, workspace, date, len(content), sha256(content).hexdigest(), date), content,
        )

    def client_available(self):
        return self.client

    def read_state(self):
        return self.state

    def write_state(self, state):
        self.state = state

    def new_workspace(self):
        return "here"

    def authorize(self, workspace, open_browser, cancelled):
        self.calls.append("authorize")
        if not open_browser("https://accounts.invalid/"):
            raise DriveError(DriveFailure.BROWSER_UNAVAILABLE)
        self._step("consent", cancelled)

    def revoke(self, workspace, cancelled):
        self._step("revoke", cancelled)
        return True

    def forget(self, workspace):
        self._step("forget")

    def list_copies(self, workspace, cancelled):
        self._step("list", cancelled)
        return [copy for copy, _content in self.copies.values()]

    def create_copy(self, workspace, content, cancelled):
        self._step("create", cancelled)
        self.add(workspace, content.date, content.content)

    def replace_copy(self, workspace, copy, content, cancelled):
        self._step("replace", cancelled)
        del self.copies[copy.id]
        self.add(workspace, content.date, content.content)

    def trash_copy(self, workspace, copy, cancelled):
        self._step("trash", cancelled)
        del self.copies[copy.id]

    def read_retained(self, entry):
        return read_retained(entry)

    def digest_retained(self, entry):
        return digest_retained(entry)

    def download_copy(self, workspace, copy, cancelled):
        self._step("download", cancelled)
        return self.copies[copy.id][1]


class GtkDriveTests(GtkHouseholdControls):
    number = 0

    def setUp(self):
        self.pages = []
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
        }))
        self.enterContext(patch.object(UtilityTrackerApp, "install_system_icon"))
        self.opened = []

        def open_browser(url):
            self.opened.append((url, get_ident()))
            return True

        self.enterContext(patch("gtk_ui.drive_settings._open_browser", open_browser))
        self.database = self.root / "working.sqlite3"
        SQLiteCatalogueInitialConfiguration(self.database).complete()
        self.registry = SQLiteBackups(clock=lambda: self.now)
        self.now = NOW
        self.backups = self.registry.bind(self.registry.select(None, lambda: self.database))
        self.restarts = []

    def monthly(self, *dates):
        """Create retained monthly copies and leave the schedule enabled."""
        self.backups.configure(True, 3)
        for date in dates:
            self.now = date
            self.backups.run_monthly()
        self.now = NOW

    def launch(self, drive=None):
        workflow = None if drive is None else DriveWorkflow(drive, lambda: NOW)
        app = UtilityTrackerApp(WorkspaceLaunch(
            desktop=build_desktop_application(database=self.database),
            commit=lambda: self.backups, restart_with=self.restarts.append,
            drive_workflow=workflow,
        ))
        GtkDriveTests.number += 1
        app.set_application_id(f"{app.get_application_id()}.DriveTest{GtkDriveTests.number}")
        app.register(None)
        app.activate()
        self.addCleanup(self.close, app)
        return app

    def close(self, app):
        for window in app.get_windows():
            window.destroy()
        app.do_shutdown()
        self.drain()

    def wait(self, condition):
        deadline = monotonic() + 10
        while not condition():
            self.assertLess(monotonic(), deadline, "Timed out")
            self.drain()
            sleep(0.005)
        self.drain()

    def idle(self, app):
        self.wait(lambda: not app.backup_session.busy and (
            app.drive is None or app.drive.status.activity is None
        ))

    def settings(self, app):
        self.click(app.sidebar['settings'])
        return app.backup_settings

    def shown(self, root, title):
        """Return a visible button, or None."""
        return next((widget for widget in descendants(root) if isinstance(widget, Gtk.Button)
                     and widget.get_label() == title and widget.get_mapped()), None)

    def enabled(self, root):
        return {title for title in (CONNECT, COPY, DISCONNECT, CANCEL)
                if (button := self.shown(root, title)) is not None and button.is_sensitive()}

    def dialog(self, title):
        return next((window for window in getattr(Gtk.Window, "list_toplevels")()
                     if window.get_visible() and window.get_title() == title), None)

    def restores(self, settings):
        return [widget for widget in descendants(settings.monthly)
                if isinstance(widget, Gtk.Button) and widget.get_label() == "Відновити…"]

    def test_new_installation_connects_and_restores_a_copy_of_another(self):
        content = self.backups.copy_current().content
        drive = MemoryDrive(connected=False)
        drive.add("another", NOW.replace(month=4), content)
        app = self.launch(drive)
        first_window, first = app.win, self.settings(app)
        app.activate()
        second = self.settings(app)
        self.idle(app)
        self.assertEqual([], drive.calls)
        for settings in (first, second):
            self.assertEqual({CONNECT}, self.enabled(settings.drive.section))
            self.assertIn("не шифрує", self.rendered(settings.drive.section))
            self.assertTrue(settings.drive.privacy.get_visible())

        reached, _release = drive.hold("consent")
        self.click(self.shown(first.drive.section, CONNECT))
        self.wait(reached.is_set)
        self.drain()
        self.assertEqual([("https://accounts.invalid/", get_ident())], self.opened)
        for settings in (first, second):
            self.assertEqual({CANCEL}, self.enabled(settings.drive.section))
        self.click(self.shown(second.drive.section, CANCEL))
        self.idle(app)
        self.assertEqual("", first.drive.alert.get_text())
        self.assertEqual({CONNECT}, self.enabled(first.drive.section))

        drive.held.clear()
        self.click(self.shown(first.drive.section, CONNECT))
        self.idle(app)
        self.assertNotIn("create", drive.calls)
        for settings in (first, second):
            self.assertEqual({COPY, DISCONNECT}, self.enabled(settings.drive.section))
            self.assertTrue(settings.drive.schedule_off.get_visible())
            text = self.rendered(settings.monthly)
            self.assertIn("20.04.2026 09:30", text)
            self.assertIn("Квітень 2026", text)
            self.assertIn("Інша інсталяція", text)
            self.assertNotIn("На комп'ютері", text)
        self.assertNotIn("download", drive.calls)

        reached, release = drive.hold("download")
        restore, = self.restores(first)
        self.click(restore)
        self.wait(reached.is_set)
        self.drain()
        self.assertIsNone(self.dialog(RESTORE))
        self.assertEqual({CANCEL}, self.enabled(first.drive.section))
        self.assertFalse(restore.is_sensitive())
        release.set()
        self.idle(app)
        dialog = self.dialog(RESTORE)
        assert dialog is not None
        self.assertIs(first_window, dialog.get_transient_for())
        self.assertIn("20.04.2026 09:30. На Диску, Інша інсталяція", self.rendered(dialog))
        self.assertEqual([], self.restarts)
        self.click(self.shown(dialog, "Підтвердити й перезапустити"))
        self.idle(app)
        candidate, = self.restarts
        self.assertEqual(self.database.parent, candidate.path.parent)
        self.assertEqual("here", drive.state.workspace)

    def test_download_is_dropped_with_its_window_and_reports_a_changed_copy(self):
        drive = MemoryDrive()
        drive.add("here", NOW.replace(month=4), b"content")
        app = self.launch(drive)
        first = self.settings(app)
        app.activate()
        second_window, second = app.win, self.settings(app)
        self.idle(app)
        reached, _release = drive.hold("download")
        self.click(self.restores(second)[0])
        self.wait(reached.is_set)
        second_window.destroy()
        self.idle(app)
        self.assertIsNone(self.dialog(RESTORE))
        self.assertEqual("", first.drive.alert.get_text())

        drive.held.clear()
        reached, release = drive.hold("download")
        self.click(self.restores(first)[0])
        self.wait(reached.is_set)
        self.drain()
        release.set()
        for thread in threads():
            if thread.name == "google-drive":
                thread.join(10)
                self.assertFalse(thread.is_alive())
        self.click(self.shown(first.drive.section, CANCEL))
        self.idle(app)
        self.assertIsNone(self.dialog(RESTORE))
        self.assertEqual("", first.drive.alert.get_text())

        drive.failures["download"] = DriveFailure.COPY_CHANGED
        restore, = self.restores(first)
        drive.copies.clear()
        self.click(restore)
        self.idle(app)
        self.assertIsNone(self.dialog(RESTORE))
        self.assertIn("змінено або видалено", first.drive.alert.get_text())
        self.assertEqual([], self.restores(first))
        self.assertIsNone(drive.state.last_failure)

    def test_automatic_pass_follows_the_monthly_step(self):
        for failed in (True, False):
            with self.subTest(failed=failed):
                self.monthly(NOW.replace(month=5))
                drive = MemoryDrive()
                order = []
                run_monthly = self.backups.run_monthly

                def monthly():
                    order.append(tuple(drive.calls))
                    if failed:
                        raise BackupError("disk is full")
                    return run_monthly()

                with patch.object(self.backups, "run_monthly", side_effect=monthly):
                    app = self.launch(drive)
                    settings = self.settings(app)
                    self.wait(lambda: "create" in drive.calls)
                    self.idle(app)
                self.assertEqual([()], order)
                months = {copy.month for copy, _content in drive.copies.values()}
                self.assertEqual({"2026-05"} if failed else {"2026-05", "2026-06"}, months)
                self.assertEqual(len(months), self.rendered(settings.monthly).count("На Диску"))
                self.assertIn("Останнє копіювання: 20.06.2026", self.rendered(settings.drive.section))
                self.close(app)

    def test_held_drive_operation_blocks_neither_backups_nor_closing(self):
        self.monthly(NOW.replace(month=5))
        drive = MemoryDrive()
        reached, release = drive.hold("list")
        self.addCleanup(release.set)
        list_copies = drive.list_copies
        with patch.object(drive, "list_copies", lambda workspace, _cancelled: list_copies(
            workspace, lambda: False,
        )):
            app = self.launch(drive)
            settings = self.settings(app)
            self.wait(reached.is_set)
            self.wait(lambda: not app.backup_session.busy and self.restores(settings))
            target = self.root / "manual.sqlite3"
            app.backup_session.submit(
                lambda: self.backups.create_manual(target), lambda _entry: None, self.fail,
            )
            self.wait(lambda: not app.backup_session.busy)
            self.assertTrue(target.is_file())
            self.assertEqual(set(), self.enabled(settings.drive.section))
            local = self.restores(settings)[0]
            self.assertTrue(local.is_sensitive())
            self.click(local)
            dialog = self.dialog(RESTORE)
            assert dialog is not None
            self.assertIn(str(self.backups.view().monthly[0].path), self.rendered(dialog))
            dialog.destroy()
            started = monotonic()
            app.win.destroy()
            app.do_shutdown()
            self.assertLess(monotonic() - started, 2)

    def test_copy_now_disconnect_and_failures(self):
        drive = MemoryDrive()
        app = self.launch(drive)
        settings = self.settings(app)
        section = settings.drive.section
        self.idle(app)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def held():
            started.set()
            release.wait(10)

        app.backup_session.submit(held, lambda _none: None, self.fail)
        self.wait(started.is_set)
        self.assertEqual({DISCONNECT}, self.enabled(section))
        release.set()
        self.idle(app)

        self.click(self.shown(section, COPY))
        self.idle(app)
        self.assertIn("На Диску", self.rendered(settings.monthly))
        drive.failures["replace"] = DriveFailure.DRIVE_FULL
        self.click(self.shown(section, COPY))
        self.idle(app)
        self.assertIn("немає вільного місця", settings.drive.alert.get_text())
        with patch.object(self.backups, "copy_current", side_effect=BackupError("busy")):
            self.click(self.shown(section, COPY))
            self.idle(app)
        self.assertIn("Копіювання на Google Диск не виконано", settings.drive.alert.get_text())

        drive.client = False
        self.click(app.sidebar['getting-started'])
        self.settings(app)
        self.assertEqual({DISCONNECT}, self.enabled(section))
        self.click(self.shown(section, DISCONNECT))
        dialog = self.dialog("Відключити Google Диск")
        assert dialog is not None
        self.assertIn("На інших комп'ютерах", self.rendered(dialog))
        self.assertIn("залишаться на Google Диску", self.rendered(dialog))
        self.assertNotIn("revoke", drive.calls)
        drive.failures["revoke"] = DriveFailure.NETWORK
        self.click(self.shown(dialog, DISCONNECT))
        self.idle(app)
        self.assertEqual(set(), self.enabled(section))
        self.assertIn("немає файлу налаштувань", self.rendered(section))
        self.assertIn("https://myaccount.google.com/connections", self.rendered(section))
        self.assertNotIn("На Диску", self.rendered(settings.monthly))

    def test_local_copies_restore_without_drive_and_after_a_failed_listing(self):
        self.monthly(NOW.replace(month=5), NOW)
        lost = MemoryDrive()
        lost.failures["list"] = DriveFailure.NETWORK
        lost.failures["create"] = DriveFailure.NETWORK
        for drive in (None, MemoryDrive(connected=False), lost):
            with self.subTest(drive=drive and drive.state.connection):
                if drive is lost:
                    self.backups.configure(False, 3)
                app = self.launch(drive)
                settings = self.settings(app)
                self.idle(app)
                self.assertEqual(drive is not None, settings.drive.section.get_visible())
                if drive is not None and drive is lost:
                    self.assertIn("Не вдалося отримати список", settings.drive.alert.get_text())
                    self.assertIsNone(drive.state.last_failure)
                self.assertNotIn("На Диску", self.rendered(settings.monthly))
                self.assertEqual(2, len(self.restores(settings)))
                self.click(self.restores(settings)[0])
                dialog = self.dialog(RESTORE)
                assert dialog is not None
                before = len(self.restarts)
                self.click(self.shown(dialog, "Підтвердити й перезапустити"))
                self.idle(app)
                self.assertEqual(before + 1, len(self.restarts))
                if drive is not None:
                    self.assertNotIn("download", drive.calls)
                self.close(app)

    def test_rendered_states(self):
        """Render every state of the section and the list for visual inspection."""
        if not environ.get("GTK_FORM_RENDER_DIR"):
            self.skipTest("GTK_FORM_RENDER_DIR is not set")
        content = self.backups.copy_current().content
        self.monthly(NOW.replace(month=4), NOW.replace(month=5), NOW)
        self.backups.configure(False, 3)
        drive = MemoryDrive(connected=False)
        april, may, june = reversed(self.backups.view().monthly)
        for workspace, entry in (("here", april), ("another", may)):
            drive.add(workspace, entry.date, entry.path.read_bytes())
        drive.add("here", NOW.replace(day=28), content + b"later")
        drive.add("another", NOW.replace(month=2), content + b"other")
        app = self.launch(drive)
        settings = self.settings(app)
        page = app.stack.get_visible_child()
        manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
        self.addCleanup(manager.set_color_scheme, manager.get_color_scheme())

        def render(name, target=None, *, modal=None):
            for theme in ("light", "dark"):
                manager.set_color_scheme(getattr(Adw.ColorScheme, f"FORCE_{theme.upper()}"))
                for width, height in ((1200, 800), (1024, 700)):
                    app.win.set_default_size(width, height)
                    settle()
                    top = (target or settings.drive.section).compute_bounds(page.get_child().get_child())[1]
                    page.get_vadjustment().set_value(max(0, top.get_y() - 24))
                    settle()
                    suffix = f"{name}-{theme}-{width}x{height}"
                    self.assertEqual((width, height), capture(app.win, f"drive-{suffix}").size)
                    if modal is not None:
                        capture(modal, f"drive-{suffix}-dialog")

        def set_state(**changes):
            for name, value in changes.items():
                setattr(drive, name, value)
            session = app.drive
            assert session is not None
            session.refresh()
            self.idle(app)

        def held(step, name, button):
            reached, release = drive.hold(step)
            self.click(button)
            self.wait(reached.is_set)
            render(name)
            return release

        def rows(name):
            render(name, settings.monthly.get_parent())

        self.idle(app)
        render("not-connected")
        rows("list-local-only")
        set_state(client=False)
        render("unavailable")
        set_state(client=True)
        held("consent", "waiting-for-browser", self.shown(page, CONNECT))
        self.click(self.shown(page, CANCEL))
        self.idle(app)
        drive.held.clear()
        drive.failures["consent"] = DriveFailure.ACCESS_DENIED
        self.click(self.shown(page, CONNECT))
        self.idle(app)
        render("connect-failed")
        reached, release = drive.hold("list")
        self.click(self.shown(page, CONNECT))
        self.wait(reached.is_set)
        render("loading-list")
        release.set()
        self.idle(app)
        render("connected-schedule-off")
        rows("list-every-mark")
        self.backups.configure(True, 3)
        self.click(app.sidebar['getting-started'])
        settings._needs_refresh = True
        self.click(app.sidebar['settings'])
        self.idle(app)
        render("connected-never-copied")

        release = held("replace", "copying", self.shown(page, COPY))
        release.set()
        self.idle(app)
        render("last-success")
        drive.failures["replace"] = DriveFailure.DRIVE_FULL
        self.click(self.shown(page, COPY))
        self.idle(app)
        render("drive-full")

        connected = DriveState("here", DriveConnection.CONNECTED, NOW, DriveCopyFailure(
            DriveFailure.NETWORK, NOW.replace(day=21),
        ))
        set_state(state=connected)
        render("last-failure")
        connected = DriveState("here", DriveConnection.CONNECTED, NOW)
        set_state(state=connected, failures={"list": DriveFailure.NETWORK})
        render("list-failed")
        rows("list-after-failure")
        set_state()
        remote = settings._drive_restores[0]
        release = held("download", "downloading", remote)
        rows("list-while-downloading")
        release.set()
        self.idle(app)
        dialog = self.dialog(RESTORE)
        assert dialog is not None
        render("restore-confirmation", modal=dialog)
        dialog.destroy()
        drive.failures["download"] = DriveFailure.COPY_CHANGED
        self.click(settings._drive_restores[0])
        self.idle(app)
        render("download-failed")
        self.click(self.shown(page, DISCONNECT))
        dialog = self.dialog("Відключити Google Диск")
        render("disconnect-confirmation", modal=dialog)
        drive.failures["revoke"] = DriveFailure.NETWORK
        self.click(self.shown(dialog, DISCONNECT))
        self.idle(app)
        render("disconnected-access-remains")
        set_state(state=DriveState("here", DriveConnection.CONNECT_AGAIN, NOW))
        render("connect-again")
        set_state(client=False)
        render("unavailable-still-connected")
        set_state(state=DriveState("here"))
        render("unavailable-access-remains")
