"""The Qt desktop on the working database: its locks, selection, restart and startup failures."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event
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
from composition.qt_application import QtDesktop
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from db_backup_registry import backup_registry_path
from qt_ui.bootstrap import create_qt_application
from qt_ui.form_style import FormFeedback


class QtLaunchTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
