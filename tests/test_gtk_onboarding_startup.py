import ast
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, Mock, patch
from zoneinfo import ZoneInfo

import db
from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.composition import build_desktop_application
from application.gtk_startup import GtkStartupCoordinator
from application.onboarding import CompleteInitialConfiguration, OnboardingError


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
            with patch("application.gtk_startup.SQLiteCatalogueInitialConfiguration", side_effect=provisioning):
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
        source = (Path(__file__).resolve().parents[1] / "app_gtk.py").read_text(encoding="utf-8")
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

    def test_onboarding_samples_kyiv_clock_once_and_keeps_it_dynamic_for_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            clock = Mock(side_effect=[
                datetime(2027, 1, 1, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
                datetime(2027, 1, 2, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
                datetime(2027, 1, 2, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
            ])
            coordinator = GtkStartupCoordinator(
                target, build_desktop_application, clock=clock,
            )
            desktop = coordinator.complete(CompleteInitialConfiguration(("gas",), {}))
            with db.get_connection(target) as connection:
                periods = {row[0] for row in connection.execute(
                    "SELECT effective_from FROM tariff_rates"
                )}
            self.assertEqual({"2026-12-01"}, periods)
            self.assertEqual("2026-12", desktop.workflows.period_form().period)
        self.assertEqual(3, clock.call_count)

    def test_absent_target_defers_build_cancel_keeps_absent_and_completion_rebuilds(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            build = Mock(return_value="fresh-desktop")
            coordinator = GtkStartupCoordinator(target, build)
            self.assertTrue(coordinator.needs_onboarding)
            self.assertIsNone(coordinator.desktop())
            build.assert_not_called()
            coordinator.onboarding()
            self.assertFalse(os.path.lexists(target))
            # Merely opening/cancelling the workflow has no persistence effect.
            self.assertFalse(os.path.lexists(target))
            result = coordinator.complete(CompleteInitialConfiguration(("gas",), {}))
            self.assertEqual("fresh-desktop", result)
            build.assert_called_once_with(database=target, clock=ANY)
            self.assertTrue(target.is_file())

    def test_existing_target_bypasses_onboarding_and_builds_normal_desktop(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            target.touch()
            build = Mock(return_value="desktop")
            coordinator = GtkStartupCoordinator(target, build)
            self.assertFalse(coordinator.needs_onboarding)
            self.assertEqual("desktop", coordinator.desktop())
            with self.assertRaises(RuntimeError):
                coordinator.onboarding()

    def test_completion_promotes_before_fresh_build_and_stops_on_promotion_error(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            events = []
            build = Mock(side_effect=lambda **kwargs: events.append("build") or "desktop")
            coordinator = GtkStartupCoordinator(
                target, build, before_build=lambda: events.append("promote"),
            )
            coordinator.complete(CompleteInitialConfiguration(("gas",), {}))
            self.assertEqual(["promote", "build"], events)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            build = Mock()
            coordinator = GtkStartupCoordinator(
                target, build,
                before_build=lambda: (_ for _ in ()).throw(RuntimeError("lock failed")),
            )
            with self.assertRaisesRegex(RuntimeError, "lock failed"):
                coordinator.complete(CompleteInitialConfiguration(("gas",), {}))
            build.assert_not_called()


class GtkArgumentTests(unittest.TestCase):
    def test_default_and_gtk_arguments_are_preserved(self):
        from application.gtk_startup import prepare_gtk_arguments

        default = Mock(return_value='default.db')
        self.assertEqual(('default.db', False, ['app', '--gapplication-service']),
                         prepare_gtk_arguments(['app', '--gapplication-service'], default))
        default.assert_called_once_with()

    def test_explicit_path_is_resolved_and_removed_from_gtk_arguments(self):
        import sqlite3

        from application.gtk_startup import prepare_gtk_arguments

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

        from application.gtk_startup import run_gtk_application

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
