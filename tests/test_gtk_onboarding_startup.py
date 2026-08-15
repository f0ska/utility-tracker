import ast
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY, Mock
from zoneinfo import ZoneInfo

import db
from application.composition import build_desktop_application
from application.gtk_startup import GtkStartupCoordinator
from application.onboarding import CompleteInitialConfiguration


class GtkOnboardingStartupTests(unittest.TestCase):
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
