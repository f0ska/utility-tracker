"""The Qt desktop on the working database: its locks, selection, restart and startup failures."""
import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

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

    def run_application(self, act, arguments=("--local-database",)) -> int:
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
            ["app_qt.py", "--local-database", "--backup-handoff", str(self.database), str(candidate)],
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
        arguments = ["app_qt.py", "--local-database"]
        for platform, frozen, expected in (
            ("linux", False, ["python", *arguments]), ("linux", True, ["python", "--local-database"]),
            ("win32", False, ["python", *arguments]), ("win32", True, ["python", "--local-database"]),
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

        self.assertEqual(0, self.run_application(act, ("--local-database", "--database", str(other))))
        self.assertEqual(self.database, self.selected())
        self.assertEqual(2, self.run_application(self.fail, ("--local-database", "--database", str(self.root))))
        self.assertEqual(1, len(self.messages))

    def test_local_mode_rejects_every_operational_mode_before_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            with sqlite3.connect(source) as connection:
                connection.execute("CREATE TABLE facts (value TEXT)")
            destination = root / "destination.sqlite3"
            cases = (
                (("--lock-probe", "0"), "--local-database cannot be used with --lock-probe"),
                (("--gui-probe", "0"), "--local-database cannot be used with --gui-probe"),
                (("--timezone-probe",), "--local-database cannot be used with --timezone-probe"),
                (
                    (
                        "--database", str(destination),
                        "--prepare-preview-from", str(source),
                    ),
                    "--local-database cannot be used with --prepare-preview-from",
                ),
            )
            for mode, expected in cases:
                with self.subTest(mode=mode), patch(
                    "app_qt.working_database_path"
                ) as local_path, patch("app_qt.create_qt_application") as create_application, patch(
                    "app_qt.open_packaged_qt_database"
                ) as packaged, patch("app_qt.kyiv_clock") as clock, patch(
                    "app_qt.preview_database_path"
                ) as preview_path, patch("app_qt.validate_preview_backup_paths") as backup_paths, patch(
                    "app_qt.create_verified_database_backup_canonical"
                ) as backup:
                    stderr = io.StringIO()
                    with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                        app_qt.main(["--local-database", *mode])
                self.assertEqual(2, error.exception.code)
                self.assertIn(expected, stderr.getvalue())
                local_path.assert_not_called()
                create_application.assert_not_called()
                packaged.assert_not_called()
                clock.assert_not_called()
                preview_path.assert_not_called()
                backup_paths.assert_not_called()
                backup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
