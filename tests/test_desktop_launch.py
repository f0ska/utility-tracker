import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import ANY, Mock, patch

import db
from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.onboarding import OnboardingError
from composition import build_desktop_application
from composition.launch import WorkspaceLaunch, run_desktop
from database_safety import DatabaseWriterLockError


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "utility.sqlite"
        self.events = []

    def launch(self, target, promote=None):
        lock = Mock()
        lock.promote.side_effect = promote or (lambda: self.events.append("promote"))
        return WorkspaceLaunch(database=target, writer_lock=lock)

    def building(self, build):
        return patch("composition.launch.build_desktop_application", side_effect=build)

    def test_catalogue_is_published_before_build_and_preserves_a_competing_target(self):
        def build(**arguments):
            self.events.append("build")
            return build_desktop_application(**arguments)

        def collide(_source, destination):
            destination.write_bytes(b"competing data")
            raise FileExistsError

        def provisioning(path, *, now):
            return SQLiteCatalogueInitialConfiguration(path, now=now, link=collide)

        launch = self.launch(self.target)
        with self.building(build), patch(
            "composition.launch.SQLiteCatalogueInitialConfiguration", side_effect=provisioning,
        ), self.assertRaisesRegex(OnboardingError, "База даних вже існує"):
            launch.open()
        self.assertEqual(b"competing data", self.target.read_bytes())
        self.assertEqual([], self.events)
        self.assertEqual((self.target,), tuple(self.root.iterdir()))

        untouched = self.root / "clean.sqlite"
        launch = self.launch(untouched)
        with self.building(build):
            desktop = launch.open()
            self.assertIs(desktop, launch.open())
        self.assertEqual(["promote", "build"], self.events)
        self.assertEqual((), desktop.workflows.list_households())
        self.assertEqual("household_catalogue", db.database_origin(untouched))
        self.assertTrue(launch.catalogue_only)
        build_desktop_application(database=untouched)
        with db.get_connection(untouched) as connection:
            for table in (
                "tariffs", "tariff_rates", "accounts", "utility_services", "meter_channels",
                "tariff_components", "quantity_defaults", "utility_service_types",
            ):
                with self.subTest(table=table):
                    self.assertEqual(0, connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def test_existing_target_bypasses_publication(self):
        self.target.touch()
        with self.building(lambda **_arguments: "desktop"):
            self.assertEqual("desktop", self.launch(self.target).open())
        self.assertEqual([], self.events)
        self.assertEqual(b"", self.target.read_bytes())

    def test_failed_promotion_can_be_presented_again(self):
        launch = self.launch(self.target, Mock(side_effect=[DatabaseWriterLockError("busy"), None]))
        view, backups = Mock(), Mock()
        with self.building(lambda **_arguments: "desktop") as build:
            launch.present(view, backups)
            build.assert_not_called()
            self.assertTrue(self.target.is_file())
            self.assertEqual(["show_first_run_failure"], [call[0] for call in view.method_calls])
            backups.start.assert_not_called()
            launch.present(view, backups)
            build.assert_called_once_with(database=self.target, clock=ANY)
        view.show_workspace.assert_called_once_with("desktop")
        backups.start.assert_called_once_with(None)


class PresentationTests(unittest.TestCase):
    def test_selection_is_recorded_once_and_only_after_the_workspace_is_shown(self):
        events = []
        commits: Iterator[Any] = iter((
            DatabaseWriterLockError("Database is already open by another UtilityTracker process"), "backups",
        ))

        def commit():
            events.append("commit")
            result = next(commits)
            if isinstance(result, Exception):
                raise result
            return result

        view, backups = Mock(), Mock()
        view.show_workspace.side_effect = lambda _desktop: events.append("workspace")
        launch = WorkspaceLaunch(desktop=Mock(), commit=commit)
        with self.assertLogs("utilitytracker.launch", "ERROR"):
            launch.present(view, backups)
        recovery, = view.show_recovery.call_args.args
        self.assertIn("уже відкрито в іншому вікні", recovery.message)
        backups.start.assert_not_called()
        launch.present(view, backups)
        launch.present(view, backups)
        self.assertEqual(["workspace", "commit"] * 2 + ["workspace"], events)
        backups.start.assert_called_once_with("backups")


class BackupLaunchTests(unittest.TestCase):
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

    def launch(self, argv, run) -> Any:
        class Desktop:
            def __init__(self, launch):
                self.launch = launch

            def run(self, remaining):
                return run(remaining, self.launch)

        return run_desktop(
            argv, lambda: self.original, Desktop,
            settings=self.settings, restart=lambda args: args,
        )

    def test_unusable_explicit_database_is_refused_before_any_window(self):
        text = self.root / "text.sqlite3"
        text.write_text("not sqlite")
        for path, reason in (
            (self.root / "missing", "not a regular file"), (self.root, "not a regular file"),
            (text, "not a SQLite database"),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(
                ValueError, f"Invalid --database path .*{reason}",
            ):
                self.launch(["app", "--database", str(path)], self.fail)

    def test_failed_default_selection_opens_only_an_independent_message_window(self):
        for error in (OSError("data unavailable"), ValueError("broken registry")):
            with self.subTest(error=error):
                create = Mock()
                create.return_value.run.return_value = 0
                self.assertEqual(2, run_desktop(
                    ["app"], Mock(side_effect=error), create,
                    settings=self.settings, restart=Mock(),
                ))
                launch, = create.call_args.args
                self.assertEqual(
                    (None, True, str(error)), (launch.database, launch.standalone, launch.issue),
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

        def prepare(_args, launch):
            workflow = launch.commit()
            workflow.configure(True, 5)
            self.write_restore_marker("manual snapshot")
            workflow.create_manual(manual)
            self.write_restore_marker("later live data")
            candidate = workflow.prepare_restore(manual)
            return candidate, launch.restart_with(candidate)

        candidate, handoff = self.launch(via_original, prepare)
        self.assertEqual(
            ["app", "--display", ":77", "--database", str(candidate.path),
             "--backup-handoff", str(self.original), str(candidate.path)], handoff,
        )

        def initialize(args, launch):
            self.assertEqual(["app", "--display", ":77"], args)
            self.assertEqual(candidate.path, launch.database)
            for path in (self.original, candidate.path):
                with self.assertRaises(DatabaseWriterLockError), DatabaseWriterLock(path):
                    self.fail("Handoff must lock both members before initializing")
            workflow = launch.commit()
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
            def reopen(_args, launch):
                self.assertEqual(active, launch.database)
                return launch.commit().view()

            view = self.launch(["app", "--database", str(active)], reopen)
            self.assertEqual((True, 5), (view.enabled, view.retention))
            self.assertEqual([previous], [entry.path for entry in view.previous])

        def delete_closed_member(_args, launch):
            workflow = launch.commit()
            retained, = workflow.view().previous
            with DatabaseWriterLock(candidate.path):
                with self.assertRaisesRegex(BackupError, "already open"):
                    workflow.delete(retained)
            workflow.delete(retained)
            return workflow.view()

        view = self.launch(via_original, delete_closed_member)
        self.assertFalse(candidate.path.exists())
        self.assertEqual((), view.previous)
        view = self.launch(via_original, lambda _args, launch: launch.commit().view())
        self.assertEqual((True, 5), (view.enabled, view.retention))

    def test_interrupted_default_handoff_and_missing_selection_recovery(self):
        def prepare(_args, launch):
            workflow = launch.commit()
            workflow.configure(True, 3)
            self.write_restore_marker("monthly snapshot")
            monthly = workflow.run_monthly()
            assert monthly is not None
            self.write_restore_marker("later live data")
            candidate = workflow.prepare_restore(monthly)
            return candidate, launch.restart_with(candidate), monthly.path

        candidate, handoff, monthly = self.launch(["app"], prepare)

        def interrupt(_args, launch):
            self.assertEqual(candidate.path, launch.database)
            return 2

        self.assertEqual(2, self.launch(handoff, interrupt))
        self.assertEqual(self.original, self.launch(["app"], lambda _, launch: launch.database))

        self.launch(handoff, lambda _, launch: launch.commit())
        self.assert_restore_marker(candidate.path, "monthly snapshot")
        self.assert_restore_marker(monthly, "monthly snapshot")
        self.assert_restore_marker(self.original, "later live data")

        def recover(_args, launch):
            self.assertEqual(candidate.path, launch.database)
            issue = launch.issue
            self.assertIsNotNone(issue)
            workflow, previous = launch.recover(issue)
            self.assertEqual([self.original], [row.path for row in previous])
            return launch.restart_with(workflow.prepare_switch(previous[0]))

        # Writing invalid content keeps the recorded inode and exercises argument validation.
        candidate.path.write_bytes(b"unreadable SQLite content")
        self.launch(["app"], recover)
        self.assertEqual(b"unreadable SQLite content", candidate.path.read_bytes())
        candidate.path.unlink()
        returned = self.launch(["app"], recover)
        self.assertFalse(candidate.path.exists())
        def initialize_return(_args, launch):
            self.assertIsNone(launch.issue)
            launch.commit()

        self.launch(returned, initialize_return)
        self.assertEqual(self.original, self.launch(["app"], lambda _, launch: launch.database))

    def test_failed_handoff_can_restart_outgoing_without_retained_history(self):
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                ordinary = ["app", "--display", ":77"]
                if standalone:
                    ordinary.extend(("--database", str(self.original)))

                def prepare(_args, launch):
                    self.assertEqual(standalone, launch.drive_workflow is None)
                    if not standalone:
                        drive = launch.drive_workflow
                        self.assertFalse(drive.view().can_connect)
                        client = self.root / "config" / "utilitytracker" / "google-client.json"
                        client.parent.mkdir(parents=True, exist_ok=True)
                        client.write_text('{"installed": {"client_id": "client"}}')
                        self.assertTrue(drive.view().can_connect)
                    workflow = launch.commit()
                    candidate = workflow.prepare_restore(self.original)
                    return candidate, launch.restart_with(candidate)

                candidate, handoff = self.launch(ordinary, prepare)

                def recover(_args, launch):
                    workflow, previous = launch.recover("initialization failed")
                    self.assertEqual((), previous)
                    self.assertIsNotNone(workflow)
                    return launch.restart_current()

                self.assertEqual(ordinary, self.launch(handoff, recover))
                candidate.path.unlink()
                self.assertEqual(ordinary, self.launch(handoff, recover))
                self.assertEqual(self.original, self.launch(ordinary, lambda _, launch: launch.database))
