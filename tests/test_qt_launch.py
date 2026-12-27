"""The Qt desktop on the working database: its locks, selection, restart and startup failures."""
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton

import app_qt
import db
from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups
from adapters.updates.releases import GitHubReleases
from application.updates import InstallStage
from composition.qt_application import QtDesktop
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from db_backup_registry import backup_registry_path
from qt_ui.bootstrap import create_qt_application
from qt_ui.form_style import FormFeedback
from qt_ui.shell import QtShell
from tests.release_server import ReleaseServer
from tests.update_fake import MemoryInstaller

ROOT = Path(__file__).resolve().parents[1]
INTERPRETER = sys.executable


class LaunchTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["test-qt-launch"])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
        }))
        self.database = self.root / "data/utilitytracker/utility_tracker.db"
        self.messages = []
        self.enterContext(patch(
            "app_qt.QMessageBox.critical", side_effect=lambda *arguments: self.messages.append(arguments[-1]),
        ))
        self.enterContext(patch("app_qt.sys.argv", ["app_qt.py"]))

    def run_application(self, act, arguments=()) -> int:
        """Run until the window closes; act gets the desktop once its window is shown."""
        failures = []
        desktops: list[QtDesktop] = []

        class Observed(QtDesktop):
            def __init__(self, *arguments: Any, **options: Any):
                super().__init__(*arguments, **options)
                desktops.append(self)

        def perform():
            if not desktops:
                return
            desktop = desktops[-1]
            if desktop.window is None or desktop.backup_session.busy:
                timer.start(5)
                return
            try:
                act(desktop)
            except BaseException as error:
                failures.append(error)
                desktop.window.close()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(perform)
        timer.start(0)
        with patch("app_qt.QtDesktop", Observed):
            code = app_qt.main(list(arguments))
        timer.stop()
        for failure in failures:
            raise failure
        return code

    def create_database(self):
        self.database.parent.mkdir(parents=True)
        SQLiteCatalogueInitialConfiguration(self.database).complete()

    def assert_unlocked(self, *paths):
        for path in paths:
            with DatabaseWriterLock(path):
                pass

    def assert_locked(self, *paths):
        for path in paths:
            with self.assertRaises(DatabaseWriterLockError), DatabaseWriterLock(path):
                pass

    def selected(self) -> Path:
        return SQLiteBackups(settings=SettingsStore()).select(None, lambda: self.database).path

    def restore(self, desktop: QtDesktop) -> Path:
        workflow = desktop.backup_session.workflow
        assert workflow is not None
        candidate = workflow.prepare_restore(self.database)
        desktop._restart_with(candidate)
        return candidate.path


class QtLaunchTests(LaunchTestCase):
    def test_first_run_creates_and_selects_the_database_under_its_lock(self):
        def act(desktop):
            self.assertTrue(desktop.launch.catalogue_only)
            self.assert_locked(self.database)
            desktop.window.close()

        self.assertEqual(0, self.run_application(act))
        self.assertEqual(db.CATALOGUE_DATABASE_ORIGIN, db.database_origin(self.database))
        self.assertEqual(self.database, self.selected())
        self.assert_unlocked(self.database)

        # Desktop entries installed by earlier versions name the working database with an option.
        def reopened(desktop):
            self.assertEqual((self.database, False), (desktop.launch.database, desktop.launch.standalone))
            desktop.window.close()

        self.assertEqual(0, self.run_application(reopened, ("--local-database",)))
        self.assertEqual([], self.messages)

    def test_open_database_and_unusable_location_are_explained_in_a_window(self):
        self.create_database()
        content = self.database.read_bytes()
        with DatabaseWriterLock(self.database):
            self.assertEqual(2, self.run_application(self.fail))
        message, = self.messages
        self.assertRegex(message, "^[А-ЯІЇЄҐ]")
        self.assertEqual(content, self.database.read_bytes())

        def recovery(desktop):
            self.assertIsNone(desktop.launch.database)
            desktop.window.close()

        with patch("app_qt.working_database_path", side_effect=OSError("data unavailable")):
            self.assertEqual(2, self.run_application(recovery))

    def test_restore_starts_again_only_after_the_locks_are_released(self):
        self.create_database()
        candidates = []
        commands = []

        def act(desktop):
            candidates.append(self.restore(desktop))
            self.assert_locked(self.database)

        def execute(executable, command):
            commands.append((executable, command))
            self.assert_unlocked(self.database, *candidates)
            self.assertEqual(self.database, self.selected())
            raise SystemExit(0)

        with patch("app_qt.os.execv", side_effect=execute), self.assertRaises(SystemExit):
            self.run_application(act)
        candidate, = candidates
        (_, command), = commands
        self.assertEqual(
            ["app_qt.py", "--backup-handoff", str(self.database), str(candidate)],
            command[1:],
        )

        def restarted(desktop):
            self.assertEqual(candidate, desktop.launch.database)
            self.assert_locked(candidate)
            self.assert_unlocked(self.database)
            desktop.window.close()

        self.assertEqual(0, self.run_application(restarted, command[2:]))
        self.assertEqual(candidate, self.selected())
        self.assertEqual([], self.messages)

    def test_restart_that_cannot_start_is_explained_and_keeps_the_selection(self):
        self.create_database()
        with patch("app_qt.os.execv", side_effect=OSError(2, "exec failed")):
            self.assertEqual(2, self.run_application(self.restore))
        self.assertEqual(1, len(self.messages))
        self.assertEqual(self.database, self.selected())
        self.assert_unlocked(self.database)

    def test_restart_command_on_each_platform(self):
        arguments = ["app_qt.py", "--database"]
        for platform, frozen, expected in (
            ("linux", False, ["python", *arguments]), ("linux", True, ["python", "--database"]),
            ("win32", False, ["python", *arguments]), ("win32", True, ["python", "--database"]),
        ):
            with (
                self.subTest(platform=platform, frozen=frozen), patch.dict(os.environ),
                patch("app_qt.sys.platform", platform), patch("app_qt.sys.executable", "python"),
                patch("app_qt.sys.frozen", frozen, create=True),
                patch("app_qt.os.execv") as execv, patch("app_qt.subprocess.Popen") as start,
            ):
                os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
                app_qt._start_again(arguments)
                if platform == "win32":
                    start.assert_called_once_with(expected)
                    execv.assert_not_called()
                else:
                    execv.assert_called_once_with("python", expected)
                    start.assert_not_called()
                self.assertEqual(frozen, "PYINSTALLER_RESET_ENVIRONMENT" in os.environ)

    def test_packaged_linux_process_gives_other_programs_the_library_path_of_the_user(self):
        started = []
        for platform, frozen, original, expected in (
            ("linux", True, None, None), ("linux", True, "/user/lib", "/user/lib"), ("linux", True, "", ""),
            ("linux", False, "/user/lib", "/bundle"), ("win32", True, "/user/lib", "/bundle"),
        ):
            with (
                self.subTest(platform=platform, frozen=frozen, original=original),
                patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle"}),
                patch("app_qt.sys.platform", platform), patch("app_qt.sys.frozen", frozen, create=True),
                patch("app_qt.kyiv_clock", side_effect=lambda: started.append(os.environ.get("LD_LIBRARY_PATH"))),
            ):
                started.clear()
                os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
                if original is not None:
                    os.environ["LD_LIBRARY_PATH_ORIG"] = original
                self.assertEqual(0, app_qt.main(["--timezone-probe"]))
                self.assertEqual([expected], started)

    def test_closing_waits_for_a_running_backup_before_the_lock_is_released(self):
        self.create_database()
        events = []
        started = Event()

        def act(desktop):
            def operation():
                started.set()
                self.assertTrue(desktop.launch.cancellation.wait(10))
                self.assert_locked(self.database)
                events.append("backup stopped")

            desktop.backup_session.submit(operation, self.fail, self.fail)
            self.assertTrue(started.wait(10))
            events.append("closed")
            desktop.window.close()

        self.assertEqual(0, self.run_application(act))
        self.assertEqual(["closed", "backup stopped"], events)
        self.assert_unlocked(self.database)

    def test_no_program_starts_between_the_start_of_an_updater_and_the_end_of_this_process(self):
        self.create_database()

        class Updater(MemoryInstaller):
            def apply(self, arguments, *, replaced):
                applied.append(list(arguments))

        applied: list[list[str]] = []
        self.addCleanup(lambda: app_qt._held_until_exit.pop().close())
        self.assertEqual(0, app_qt._apply_update(Updater(), ["app_qt.py", "--database", "a b"]))
        self.assertEqual([["--database", "a b"]], applied)
        self.assert_unlocked(self.database)
        self.assert_locked(backup_registry_path())

    def test_missing_selected_database_can_be_replaced_by_a_previous_one(self):
        self.create_database()
        registry = SQLiteBackups(settings=SettingsStore())
        selection = registry.select(None, lambda: self.database)
        candidate = registry.bind(selection).prepare_restore(self.database)
        registry.commit_switch(selection, candidate)
        candidate.path.unlink()

        def act(desktop):
            self.assertIsNone(desktop.launch.desktop)
            form = desktop.window.form
            self.assertIn("Збережена база даних відсутня", form.page.findChild(FormFeedback).text())
            form.actions.findChildren(QPushButton)[-1].click()

        commands = []
        with patch("app_qt.os.execv", side_effect=lambda _executable, command: commands.append(command)):
            self.run_application(act)
        command, = commands
        self.assertEqual([str(candidate.path), str(self.database)], command[-2:])
        self.assertFalse(candidate.path.exists())

        def restarted(desktop):
            self.assertEqual(self.database, desktop.launch.database)
            desktop.window.close()

        self.assertEqual(0, self.run_application(restarted, command[2:]))
        self.assertEqual(self.database, self.selected())

    def test_standalone_database_keeps_the_working_selection(self):
        self.create_database()
        other = self.root / "other.sqlite3"
        SQLiteCatalogueInitialConfiguration(other).complete()

        def act(desktop):
            self.assertEqual((other, True, None), (
                desktop.launch.database, desktop.launch.standalone, desktop.backup_session.drive,
            ))
            desktop.window.close()

        self.assertEqual(0, self.run_application(act, ("--database", str(other))))
        self.assertEqual(self.database, self.selected())
        self.assertEqual(2, self.run_application(self.fail, ("--database", str(self.root))))
        self.assertEqual(1, len(self.messages))

    def test_lock_probe_holds_the_database_of_an_ordinary_launch(self):
        def probe():
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, app_qt.main(["--lock-probe", "0"]))
            self.assertEqual(f"LOCK_READY {self.database}\n", output.getvalue())

        with patch("app_qt.time.sleep", side_effect=lambda _seconds: self.assert_locked(self.database)) as held:
            probe()
            probe()
        self.assertEqual(2, held.call_count)
        self.assertEqual(db.CATALOGUE_DATABASE_ORIGIN, db.database_origin(self.database))
        self.assertFalse(backup_registry_path().exists())

        errors = io.StringIO()
        with DatabaseWriterLock(self.database), redirect_stderr(errors), self.assertRaises(SystemExit) as refusal:
            app_qt.main(["--lock-probe", "0"])
        self.assertEqual(2, refusal.exception.code)
        self.assertIn("already open", errors.getvalue())
        self.assertEqual([], self.messages)

    def test_probes_report_through_a_file_without_standard_streams(self):
        result = self.root / "result.txt"

        def probe(*arguments: str) -> tuple[int, str]:
            result.unlink(missing_ok=True)
            # A windowed build has no standard streams.
            with patch("sys.stdout", None), patch("sys.stderr", None):
                try:
                    code = app_qt.main([*arguments, "--probe-result", str(result)])
                except SystemExit as stopped:
                    self.assertIsInstance(stopped.code, int)
                    code = int(stopped.code or 0)
            return code, result.read_text(encoding="utf-8")

        def held(_seconds):
            self.assert_locked(self.database)
            self.assertEqual(f"LOCK_READY {self.database}\n", result.read_text(encoding="utf-8"))

        with patch("app_qt.time.sleep", side_effect=held) as sleep:
            self.assertEqual((0, f"LOCK_READY {self.database}\n"), probe("--lock-probe", "0"))
        sleep.assert_called_once()
        with DatabaseWriterLock(self.database):
            code, text = probe("--lock-probe", "0")
        self.assertEqual(2, code)
        self.assertIn("already open", text)

        self.assertEqual((0, "TIMEZONE_READY\n"), probe("--timezone-probe"))
        with patch("app_qt.kyiv_clock", side_effect=ZoneInfoNotFoundError("No time zone found")):
            code, text = probe("--timezone-probe")
        self.assertEqual(2, code)
        self.assertIn("No time zone found", text)

    def test_probe_result_never_replaces_a_file(self):
        def refused(*arguments: str, result: Path) -> None:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as refusal:
                    app_qt.main([*arguments, "--probe-result", str(result)])
            self.assertEqual(2, refusal.exception.code)

        # The probe creates this database itself before it reports.
        refused("--lock-probe", "0", result=self.database)
        self.assertEqual(db.CATALOGUE_DATABASE_ORIGIN, db.database_origin(self.database))
        content = self.database.read_bytes()
        with DatabaseWriterLock(self.database):
            refused("--lock-probe", "0", result=self.database)
        self.assertEqual(content, self.database.read_bytes())
        self.assertEqual([], list(self.database.parent.glob("*.part")))

        result, partial_result = self.root / "result.txt", self.root / "result.txt.part"
        for existing, absent in ((result, partial_result), (partial_result, result)):
            for failure in (None, ZoneInfoNotFoundError("No time zone found")):
                with self.subTest(existing=existing.name, failure=failure):
                    existing.write_bytes(b"other content")
                    with patch("app_qt.kyiv_clock", side_effect=failure):
                        refused("--timezone-probe", result=result)
                    self.assertEqual(b"other content", existing.read_bytes())
                    self.assertFalse(absent.exists())
                    existing.unlink()

    def test_database_of_earlier_packaged_versions_is_only_named(self):
        former = self.root / "data/utilitytracker-qt/utility_tracker.db"
        former.parent.mkdir(parents=True)
        former.write_bytes(b"former packaged database")
        with self.assertLogs("utilitytracker", "WARNING") as logs:
            self.assertEqual(0, self.run_application(lambda desktop: desktop.window.close()))
        record, = logs.records
        self.assertIn(str(former), record.getMessage())
        self.assertEqual(self.database, self.selected())
        with self.assertNoLogs("utilitytracker", "WARNING"):
            self.assertEqual(0, self.run_application(
                lambda desktop: desktop.window.close(), ("--database", str(self.database)),
            ))
        self.assertEqual([former], list(former.parent.iterdir()))
        self.assertEqual(b"former packaged database", former.read_bytes())


@unittest.skipUnless(sys.platform == "linux", "An AppImage runs only on Linux")
class AppImageUpdateTests(LaunchTestCase):
    """The whole way from the offer to the start of the new AppImage, with a local release server."""

    def setUp(self):
        super().setUp()
        self.create_database()
        self.server = self.enterContext(ReleaseServer().running())
        self.server.publish("1.3.0", b"new program" * 1000)
        self.enterContext(patch(
            "adapters.updates.GitHubReleases", partial(GitHubReleases, self.server.releases, timeout=5),
        ))
        self.program = self.root / "programs/UtilityTracker.AppImage"
        self.program.parent.mkdir(mode=0o755)
        self.program.write_bytes(b"old program")
        self.program.chmod(0o755)
        # The rule for the directories above has tests of its own; these belong to the test machine.
        rights = self.enterContext(patch("adapters.updates.appimage._only_user_changes", return_value=True))
        self.lose_rights = lambda: setattr(rights, "return_value", False)
        bundle = self.root / "mount/usr/bin/UtilityTracker"
        bundle.mkdir(parents=True)
        (bundle / "VERSION").write_text("1.2.3\n")
        (bundle / "assets").symlink_to(ROOT / "assets")
        self.enterContext(patch.dict(os.environ, {
            "APPIMAGE": str(self.program), "APPDIR": str(self.root / "mount"),
        }))
        self.enterContext(patch("sys.frozen", True, create=True))
        self.enterContext(patch("sys._MEIPASS", str(bundle), create=True))
        self.enterContext(patch("sys.executable", str(bundle / "UtilityTracker")))
        self.started: list[list[str]] = []
        self.enterContext(patch(
            "adapters.updates.appimage.subprocess", SimpleNamespace(Popen=self.start_program),
        ))

    def start_program(self, command):
        self.assert_unlocked(self.database, backup_registry_path())
        self.assertEqual("1", os.environ["PYINSTALLER_RESET_ENVIRONMENT"])
        self.started.append(command)

    def wait(self, condition):
        for _ in range(4000):
            self.application.processEvents()
            if condition():
                return
            Event().wait(0.002)
        self.fail("Timed out")

    def press(self, desktop, caption) -> QtShell:
        shell = desktop.window
        self.wait(shell.update_strip.isVisible)
        button = next(button for button in shell.update_strip.findChildren(QPushButton) if button.text() == caption)
        self.wait(button.isVisible)
        button.click()
        return shell

    def install(self, desktop) -> QtShell:
        shell = self.press(desktop, "Встановити")
        self.wait(lambda: desktop.update_session.status.stage is InstallStage.PREPARED)
        return shell

    def copies(self) -> list[Path]:
        return sorted((self.root / "data/utilitytracker/update-backups").glob("*"))

    def assert_kept(self, *others: Path):
        self.assertEqual(b"old program", self.program.read_bytes())
        self.assertEqual([self.program, *others], list(self.program.parent.iterdir()))
        self.assertEqual([], self.started)

    @contextmanager
    def other_window(self):
        """Run a second real process with another database until the block ends."""
        other = self.root / "other.sqlite3"
        if not other.exists():
            SQLiteCatalogueInitialConfiguration(other).complete()
        with subprocess.Popen(
            [INTERPRETER, "app_qt.py", "--database", str(other), "--lock-probe", "60"],
            cwd=ROOT, stdout=subprocess.PIPE, text=True,
        ) as process:
            try:
                assert process.stdout is not None
                self.assertIn("LOCK_READY", process.stdout.readline())
                yield
                self.assertIsNone(process.poll())
            finally:
                process.kill()

    def test_update_is_applied_with_the_arguments_of_a_restart_after_the_locks_are_released(self):
        other = self.root / "other.sqlite3"
        SQLiteCatalogueInitialConfiguration(other).complete()
        for number, (database, arguments, mounted) in enumerate((
            (self.database, [], True), (self.database, [], False),
            (other, ["--database", str(other)], True), (other, ["--database", str(other)], False),
        ), 1):
            with self.subTest(arguments=arguments, mounted=mounted), \
                    patch("adapters.updates.appimage.os.path.ismount", return_value=mounted):
                self.program.write_bytes(b"old program")
                self.server.publish("1.3.0", b"new program" * number)

                def act(desktop, change=f"changed_{number}"):
                    self.wait(desktop.window.update_strip.isVisible)
                    self.server.publish("1.4.0", b"newer program")
                    self.install(desktop)
                    with closing(sqlite3.connect(desktop.launch.database)) as connection:
                        connection.execute(f"CREATE TABLE {change} (value)")
                        connection.commit()
                    self.press(desktop, "Перезапустити")
                    self.assertFalse(desktop.window.centralWidget().isEnabled())

                self.assertEqual(0, self.run_application(act, arguments))
                self.assertEqual(
                    [[str(self.program), *([] if mounted else ["--appimage-extract-and-run"]), *arguments]], self.started,
                )
                self.started.clear()
                self.assertEqual(b"new program" * number, self.program.read_bytes())
                self.assertEqual([self.program], list(self.program.parent.iterdir()))
                copy, = self.copies()
                self.assertRegex(copy.name, r"^1\.2\.3-\d{4}-\d\d-\d\d-\d{6}\.sqlite3$")
                self.assertEqual((0o700, 0o600), (copy.parent.stat().st_mode & 0o777, copy.stat().st_mode & 0o777))
                with closing(sqlite3.connect(copy)) as connection:
                    connection.execute(f"SELECT * FROM changed_{number}")
                # The next copy may be made in the same second, and none replaces another.
                copy.unlink()
                self.server.files.pop("1.4.0")
                # The next start of this day would otherwise know the newer version already.
                (self.root / "state/utilitytracker/updates.json").unlink()
        self.assertEqual([], self.messages)

    def test_restart_into_an_update_after_a_restore_names_no_earlier_handoff(self):
        commands = []

        def restore(desktop):
            # The next start offers the version found here: its own check is not due.
            self.wait(desktop.window.update_strip.isVisible)
            self.restore(desktop)

        with patch("app_qt.os.execv", side_effect=lambda _executable, command: commands.append(command)):
            self.run_application(restore)

        def act(desktop):
            self.install(desktop)
            self.press(desktop, "Перезапустити")

        self.assertEqual(0, self.run_application(act, commands[0][1:]))
        (command,) = self.started
        self.assertEqual([str(self.program)], [part for part in command if part != "--appimage-extract-and-run"])
        self.assertEqual(Path(commands[0][-1]), self.selected())

    def test_other_window_postpones_the_restart_and_stays_open(self):
        def act(desktop):
            shell = self.install(desktop)
            with self.other_window():
                self.press(desktop, "Перезапустити")
                self.wait(shell.centralWidget().isEnabled)
                self.assertIn("Закрийте інші вікна UtilityTracker", shell.update_strip_label.text())
                self.assertEqual([], self.copies())
            # The window that has ended leaves its lock file behind.
            self.press(desktop, "Перезапустити")

        self.assertEqual(0, self.run_application(act))
        self.assertEqual((1, 1, []), (len(self.started), len(self.copies()), self.messages))

    def test_window_opened_after_the_copy_prevents_the_update(self):
        def act(desktop):
            self.install(desktop)
            self.press(desktop, "Перезапустити")

        run = app_qt.run_desktop

        def ended(*arguments, **options):
            code = run(*arguments, **options)
            self.enterContext(self.other_window())
            return code

        with patch("app_qt.run_desktop", ended):
            self.assertEqual(2, self.run_application(act))
        self.assert_kept()
        message, = self.messages
        self.assertIn("Закрийте інші вікна UtilityTracker", message)
        self.assertIn("Попередня версія залишилася", message)

    def test_program_that_can_no_longer_be_replaced_is_kept_and_explained(self):
        def act(desktop):
            self.install(desktop)
            self.lose_rights()
            self.press(desktop, "Перезапустити")

        self.assertEqual(2, self.run_application(act))
        self.assert_kept()
        message, = self.messages
        self.assertIn("Попередня версія залишилася", message)

    def test_closed_window_drops_the_download_or_the_prepared_version(self):
        def downloading(desktop):
            self.server.answer.clear()
            self.press(desktop, "Встановити")
            self.wait(lambda: desktop.update_session.status.progress > 0)
            self.assertEqual(2, len(list(self.program.parent.iterdir())))
            desktop.window.close()

        def prepared(desktop):
            self.install(desktop)
            desktop.window.close()

        for act in (downloading, prepared):
            with self.subTest(act=act.__name__):
                self.assertEqual(0, self.run_application(act))
                self.assert_kept()
                self.server.answer.set()
                self.assertEqual([], self.copies())

        def offered(desktop):
            self.assertEqual("Доступна версія 1.3.0.", desktop.window.update_strip_label.text())
            desktop.window.close()

        self.assertEqual(0, self.run_application(offered))

    def test_window_closed_during_the_copy_applies_nothing(self):
        def act(desktop):
            self.install(desktop)
            started = Event()

            def copy(_source, _target, *, cancelled):
                started.set()
                while not cancelled():
                    Event().wait(0.005)
                raise OSError("cancelled")

            self.enterContext(patch("adapters.sqlite_backups.publish_snapshot", copy))
            self.press(desktop, "Перезапустити")
            self.assertTrue(started.wait(10))
            self.assertTrue(desktop.window.close())

        self.assertEqual(0, self.run_application(act))
        self.assert_kept()
        self.assertEqual(([], []), (self.copies(), self.messages))

    def test_update_probe_describes_each_build_without_a_request(self):
        bundle = Path(getattr(sys, "_MEIPASS"))

        def probe() -> str:
            output = io.StringIO()
            with redirect_stdout(output), patch("adapters.updates.releases.urlopen", side_effect=self.fail):
                self.assertEqual(0, app_qt.main(["--update-probe"]))
            return output.getvalue()

        self.assertEqual("UPDATE_READY version=1.2.3 update=install start=extracted\n", probe())
        with patch("adapters.updates.appimage.os.path.ismount", return_value=True):
            self.assertEqual("UPDATE_READY version=1.2.3 update=install start=mounted\n", probe())
        (bundle / "VERSION").unlink()
        self.assertEqual("UPDATE_READY version=none update=install start=extracted\n", probe())
        self.lose_rights()
        self.assertEqual("UPDATE_READY version=none update=download start=extracted\n", probe())
        # A program unpacked inside the environment of another AppImage does not replace that one.
        with patch("sys.executable", str(self.root / "elsewhere/UtilityTracker")):
            self.assertEqual("UPDATE_READY version=none update=download\n", probe())
        with patch("sys.frozen", False):
            self.assertEqual("UPDATE_READY version=none update=download\n", probe())


if __name__ == "__main__":
    unittest.main()
