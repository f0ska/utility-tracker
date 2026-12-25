import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import db
from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.onboarding import OnboardingError
from composition import build_desktop_application
from composition.gtk_startup import GtkStartupCoordinator


class GtkOnboardingStartupTests(unittest.TestCase):
    def test_catalogue_startup_publishes_before_build_and_preserves_a_competing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            events = []
            coordinator = GtkStartupCoordinator(
                target,
                lambda **kwargs: events.append("build") or build_desktop_application(**kwargs),
                before_build=lambda: events.append("promote"),
            )
            def collide(_source, destination):
                destination.write_bytes(b"competing data")
                raise FileExistsError
            def provisioning(path, *, now):
                return SQLiteCatalogueInitialConfiguration(path, now=now, link=collide)
            with patch("composition.gtk_startup.SQLiteCatalogueInitialConfiguration", side_effect=provisioning):
                with self.assertRaisesRegex(OnboardingError, "База даних вже існує"):
                    coordinator.initialize_catalogue()
            self.assertEqual(b"competing data", target.read_bytes())
            self.assertEqual([], events)
            self.assertEqual((target,), tuple(Path(directory).iterdir()))

            untouched = Path(directory) / "clean.sqlite"
            coordinator = GtkStartupCoordinator(
                untouched,
                lambda **kwargs: events.append("build") or build_desktop_application(**kwargs),
                before_build=lambda: events.append("promote"),
            )
            desktop = coordinator.initialize_catalogue()
            self.assertEqual(["promote", "build"], events)
            self.assertEqual((), desktop.workflows.list_households())
            self.assertEqual("household_catalogue", db.database_origin(untouched))
            build_desktop_application(database=untouched)
            with db.get_connection(untouched) as connection:
                for table in (
                    "tariffs", "tariff_rates", "accounts", "utility_services", "meter_channels",
                    "tariff_components", "quantity_defaults", "utility_service_types",
                ):
                    with self.subTest(table=table):
                        self.assertEqual(0, connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def test_production_desktop_wrapper_accepts_and_forwards_coordinator_clock(self):
        source = (Path(__file__).resolve().parents[1] / "composition" / "gtk_application.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        application = next(
            node for node in module.body
            if isinstance(node, ast.ClassDef) and node.name == "UtilityTrackerApp"
        )
        method = next(
            node for node in application.body
            if isinstance(node, ast.FunctionDef) and node.name == "_build_desktop"
        )
        self.assertIn("clock", [argument.arg for argument in method.args.kwonlyargs])
        call = next(
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "build_desktop_application"
        )
        self.assertIn(
            ("clock", "clock"),
            [
                (keyword.arg, keyword.value.id)
                for keyword in call.keywords
                if isinstance(keyword.value, ast.Name)
            ],
        )

    def test_absent_target_defers_build_until_catalogue_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            build = Mock(return_value="fresh-desktop")
            coordinator = GtkStartupCoordinator(target, build)
            self.assertTrue(coordinator.needs_catalogue)
            self.assertIsNone(coordinator.desktop())
            build.assert_not_called()
            result = coordinator.initialize_catalogue()
            self.assertEqual("fresh-desktop", result)
            build.assert_called_once_with(database=target, clock=ANY)
            self.assertTrue(target.is_file())

    def test_existing_target_bypasses_publication_and_builds_normal_desktop(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            target.touch()
            build = Mock(return_value="desktop")
            coordinator = GtkStartupCoordinator(target, build)
            self.assertFalse(coordinator.needs_catalogue)
            self.assertEqual("desktop", coordinator.desktop())

    def test_completion_promotes_before_fresh_build_and_stops_on_promotion_error(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            events = []
            build = Mock(side_effect=lambda **kwargs: events.append("build") or "desktop")
            coordinator = GtkStartupCoordinator(
                target, build, before_build=lambda: events.append("promote"),
            )
            coordinator.initialize_catalogue()
            self.assertEqual(["promote", "build"], events)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            build = Mock()
            coordinator = GtkStartupCoordinator(
                target, build,
                before_build=Mock(side_effect=[RuntimeError("lock failed"), None]),
            )
            with self.assertRaisesRegex(RuntimeError, "lock failed"):
                coordinator.initialize_catalogue()
            build.assert_not_called()
            self.assertTrue(coordinator.needs_catalogue)
            self.assertTrue(target.is_file())
            self.assertIs(build.return_value, coordinator.initialize_catalogue())
            self.assertFalse(coordinator.needs_catalogue)
            build.assert_called_once_with(database=target, clock=ANY)


class GtkArgumentTests(unittest.TestCase):
    def test_default_and_gtk_arguments_are_preserved(self):
        from composition.gtk_startup import prepare_gtk_arguments

        default = Mock(return_value='default.db')
        self.assertEqual(('default.db', False, ['app', '--gapplication-service']),
                         prepare_gtk_arguments(['app', '--gapplication-service'], default))
        default.assert_called_once_with()

    def test_explicit_path_is_resolved_and_removed_from_gtk_arguments(self):
        import sqlite3

        from composition.gtk_startup import prepare_gtk_arguments

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'db.sqlite'
            with sqlite3.connect(path) as connection:
                connection.execute('CREATE TABLE item(id INTEGER)')
            default = Mock()
            self.assertEqual((path.resolve(), True, ['app', '--display', ':1']),
                             prepare_gtk_arguments(['app', '--display', ':1', '--database', str(path)], default))
            default.assert_not_called()
            for invalid in (path.parent / 'missing', path.parent):
                with self.assertRaisesRegex(ValueError, 'Invalid --database'):
                    prepare_gtk_arguments(['app', '--database', str(invalid)], default)
            path.write_text('not sqlite')
            with self.assertRaisesRegex(ValueError, 'not a SQLite database'):
                prepare_gtk_arguments(['app', '--database', str(path)], default)

    def test_selected_path_reaches_lock_and_application(self):
        import sqlite3

        from composition.gtk_startup import run_gtk_application

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'db.sqlite'
            with sqlite3.connect(path) as connection:
                connection.execute('CREATE TABLE item(id INTEGER)')
            from unittest.mock import MagicMock

            lock = MagicMock()
            lock.__enter__ = Mock(return_value='held-lock')
            lock.__exit__ = Mock(return_value=False)
            lock_factory = Mock(return_value=lock)
            app = Mock()
            app.run.return_value = 7
            factory = Mock(return_value=app)
            result = run_gtk_application(['app', '--database', str(path), '--help'],
                                         Mock(), lock_factory, factory)
            self.assertEqual(7, result)
            lock_factory.assert_called_once_with(path.resolve())
            factory.assert_called_once_with(database=path.resolve(), writer_lock='held-lock', standalone=True)
            app.run.assert_called_once_with(['app', '--help'])


class GtkBackupLaunchTests(unittest.TestCase):
    def setUp(self):
        import os

        from adapters.settings import SettingsStore

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_DATA_HOME": str(self.root / "data"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.original = self.root / "original.sqlite3"
        SQLiteCatalogueInitialConfiguration(self.original).complete()
        self.settings = SettingsStore()

    def launch(self, argv, run):
        from composition.gtk_startup import run_gtk_with_backups
        from database_safety import DatabaseWriterLock

        class Session:
            def __init__(self, **startup):
                self.startup = startup

            def run(self, remaining):
                return run(remaining, **self.startup)

        return run_gtk_with_backups(
            argv, lambda: self.original, DatabaseWriterLock, Session,
            settings=self.settings, restart=lambda args: args,
        )

    def test_failed_default_selection_opens_only_an_independent_message_window(self):
        from composition.gtk_startup import run_gtk_with_backups
        from database_safety import DatabaseWriterLock

        for error in (OSError("data unavailable"), ValueError("broken registry")):
            with self.subTest(error=error):
                factory = Mock()
                factory.return_value.run.return_value = 0
                self.assertEqual(2, run_gtk_with_backups(
                    ["app"], Mock(side_effect=error), DatabaseWriterLock, factory,
                    settings=self.settings, restart=Mock(),
                ))
                startup = factory.call_args.kwargs
                self.assertEqual(
                    (None, True, str(error)),
                    (startup["database"], startup["standalone"], startup["startup_issue"]),
                )

    def write_restore_marker(self, value):
        with db.get_connection(self.original) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO normalized_state(key, value) VALUES ('restore_test', ?)",
                (value,),
            )
            connection.commit()

    def assert_restore_marker(self, path, value):
        with db.get_connection(path) as connection:
            row = connection.execute(
                "SELECT value FROM normalized_state WHERE key = 'restore_test'"
            ).fetchone()
            self.assertEqual((value,), tuple(row) if row is not None else None)

    def test_standalone_handoff_keeps_settings_and_honors_explicit_members(self):
        from application.backups import BackupError
        from database_safety import DatabaseWriterLock, DatabaseWriterLockError

        via_original = ["app", "--database", str(self.original), "--display", ":77"]
        manual = self.root / "manual.sqlite3"

        def prepare(_args, **startup):
            workflow = startup["backup_startup"]()
            workflow.configure(True, 5)
            self.write_restore_marker("manual snapshot")
            workflow.create_manual(manual)
            self.write_restore_marker("later live data")
            candidate = workflow.prepare_restore(manual)
            return candidate, startup["backup_restart"](candidate)

        candidate, handoff = self.launch(via_original, prepare)
        self.assertEqual(
            ["app", "--display", ":77", "--database", str(candidate.path),
             "--backup-handoff", str(self.original), str(candidate.path)], handoff,
        )

        def initialize(args, **startup):
            self.assertEqual(["app", "--display", ":77"], args)
            self.assertEqual(candidate.path, startup["database"])
            for path in (self.original, candidate.path):
                with self.assertRaises(DatabaseWriterLockError), DatabaseWriterLock(path):
                    self.fail("Handoff must lock both members before initializing")
            workflow = startup["backup_startup"]()
            with DatabaseWriterLock(self.original):
                with self.assertRaises(DatabaseWriterLockError), DatabaseWriterLock(candidate.path):
                    self.fail("Committed workspace must retain only its active writer lock")
            return workflow.view()

        view = self.launch(handoff, initialize)
        self.assert_restore_marker(candidate.path, "manual snapshot")
        self.assert_restore_marker(manual, "manual snapshot")
        self.assert_restore_marker(self.original, "later live data")
        self.assertEqual((True, 5), (view.enabled, view.retention))
        self.assertEqual([self.original], [entry.path for entry in view.previous])

        for active, previous in ((candidate.path, self.original), (self.original, candidate.path)):
            def reopen(_args, **startup):
                self.assertEqual(active, startup["database"])
                return startup["backup_startup"]().view()

            view = self.launch(["app", "--database", str(active)], reopen)
            self.assertEqual((True, 5), (view.enabled, view.retention))
            self.assertEqual([previous], [entry.path for entry in view.previous])

        def delete_closed_member(_args, **startup):
            workflow = startup["backup_startup"]()
            retained, = workflow.view().previous
            with DatabaseWriterLock(candidate.path):
                with self.assertRaisesRegex(BackupError, "already open"):
                    workflow.delete(retained)
            workflow.delete(retained)
            return workflow.view()

        view = self.launch(via_original, delete_closed_member)
        self.assertFalse(candidate.path.exists())
        self.assertEqual((), view.previous)
        view = self.launch(via_original, lambda _args, **startup: startup["backup_startup"]().view())
        self.assertEqual((True, 5), (view.enabled, view.retention))

    def test_interrupted_default_handoff_and_missing_selection_recovery(self):
        def prepare(_args, **startup):
            workflow = startup["backup_startup"]()
            workflow.configure(True, 3)
            self.write_restore_marker("monthly snapshot")
            monthly = workflow.run_monthly()
            assert monthly is not None
            self.write_restore_marker("later live data")
            candidate = workflow.prepare_restore(monthly)
            return candidate, startup["backup_restart"](candidate), monthly.path

        candidate, handoff, monthly = self.launch(["app"], prepare)

        def interrupt(_args, **startup):
            self.assertEqual(candidate.path, startup["database"])
            return 2

        self.assertEqual(2, self.launch(handoff, interrupt))
        self.assertEqual(self.original, self.launch(["app"], lambda _, **s: s["database"]))

        self.launch(handoff, lambda _, **s: s["backup_startup"]())
        self.assert_restore_marker(candidate.path, "monthly snapshot")
        self.assert_restore_marker(monthly, "monthly snapshot")
        self.assert_restore_marker(self.original, "later live data")

        def recover(_args, **startup):
            self.assertEqual(candidate.path, startup["database"])
            issue = startup["startup_issue"]
            self.assertIsNotNone(issue)
            workflow, previous = startup["backup_recovery"](issue)
            self.assertEqual([self.original], [row.path for row in previous])
            return startup["backup_restart"](workflow.prepare_switch(previous[0]))

        # Writing invalid content keeps the recorded inode and exercises argument validation.
        candidate.path.write_bytes(b"unreadable SQLite content")
        self.launch(["app"], recover)
        self.assertEqual(b"unreadable SQLite content", candidate.path.read_bytes())
        candidate.path.unlink()
        returned = self.launch(["app"], recover)
        self.assertFalse(candidate.path.exists())
        def initialize_return(_args, **startup):
            self.assertIsNone(startup["startup_issue"])
            startup["backup_startup"]()

        self.launch(returned, initialize_return)
        self.assertEqual(self.original, self.launch(["app"], lambda _, **s: s["database"]))

    def test_failed_handoff_can_restart_outgoing_without_retained_history(self):
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                ordinary = ["app", "--display", ":77"]
                if standalone:
                    ordinary.extend(("--database", str(self.original)))

                def prepare(_args, **startup):
                    self.assertEqual(standalone, startup["drive_workflow"] is None)
                    if not standalone:
                        drive = startup["drive_workflow"]
                        self.assertFalse(drive.view().can_connect)
                        client = self.root / "config" / "utilitytracker" / "google-client.json"
                        client.parent.mkdir(parents=True, exist_ok=True)
                        client.write_text('{"installed": {"client_id": "client"}}')
                        self.assertTrue(drive.view().can_connect)
                    workflow = startup["backup_startup"]()
                    candidate = workflow.prepare_restore(self.original)
                    return candidate, startup["backup_restart"](candidate)

                candidate, handoff = self.launch(ordinary, prepare)

                def recover(_args, **startup):
                    workflow, previous = startup["backup_recovery"]("initialization failed")
                    self.assertEqual((), previous)
                    self.assertIsNotNone(workflow)
                    return startup["backup_restart_current"]()

                self.assertEqual(ordinary, self.launch(handoff, recover))
                candidate.path.unlink()
                self.assertEqual(ordinary, self.launch(handoff, recover))
                self.assertEqual(self.original, self.launch(ordinary, lambda _, **s: s["database"]))
