import importlib
import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import db
from composition import build_desktop_application
from database_safety import (
    DatabaseWriterLock,
    DatabaseWriterLockError,
    create_verified_database_backup_canonical,
    validate_preview_database_paths,
)
from paths import (
    PackagedDataPathError,
    legacy_database_candidates,
    packaged_qt_database_path,
)
from qt_storage import (
    PackagedDatabaseContentionError,
    PackagedDatabaseDirectoryError,
    PackagedDatabaseInitializationError,
    PackagedDatabaseLockError,
    _normalize_packaged_database_path,
    _PackagedQtWriterLock,
    open_packaged_qt_database,
    validate_preview_backup_paths,
)


class PackagedQtPathTests(unittest.TestCase):
    def test_importing_qt_storage_does_not_call_gtk_legacy_resolver(self):
        import sys

        original_db = sys.modules.pop("db", None)
        original_storage = sys.modules.pop("qt_storage", None)
        try:
            with patch("paths.database_path", side_effect=AssertionError("legacy resolver called")):
                importlib.import_module("qt_storage")
        finally:
            sys.modules.pop("db", None)
            sys.modules.pop("qt_storage", None)
            if original_db is not None:
                sys.modules["db"] = original_db
            if original_storage is not None:
                sys.modules["qt_storage"] = original_storage

    def test_linux_uses_absolute_xdg_data_home(self):
        path = packaged_qt_database_path(
            environ={"XDG_DATA_HOME": "/safe/data", "HOME": "/ignored"},
            platform="linux",
        )
        self.assertEqual(Path("/safe/data/utilitytracker-qt/utility_tracker.db"), path)

    def test_linux_falls_back_only_to_home_xdg_location(self):
        path = packaged_qt_database_path(environ={"HOME": "/safe/home"}, platform="linux")
        self.assertEqual(Path("/safe/home/.local/share/utilitytracker-qt/utility_tracker.db"), path)
        with self.assertRaises(PackagedDataPathError):
            packaged_qt_database_path(environ={}, platform="linux")

    def test_windows_requires_localappdata(self):
        self.assertEqual(
            Path("C:/data/utilitytracker-qt/utility_tracker.db"),
            packaged_qt_database_path(environ={"LOCALAPPDATA": "C:/data"}, platform="win32"),
        )
        with self.assertRaises(PackagedDataPathError):
            packaged_qt_database_path(environ={"APPDATA": "C:/wrong"}, platform="win32")

    def test_rejects_relative_bases_and_unsupported_platforms(self):
        for platform, environ in (
            ("linux", {"XDG_DATA_HOME": "relative"}),
            ("linux", {"HOME": "relative"}),
            ("win32", {"LOCALAPPDATA": "relative"}),
            ("darwin", {"HOME": "/safe/home"}),
        ):
            with self.subTest(platform=platform, environ=environ):
                with self.assertRaises(PackagedDataPathError):
                    packaged_qt_database_path(environ=environ, platform=platform)

    def test_legacy_candidates_are_side_effect_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            before = set(root.iterdir())
            candidates = legacy_database_candidates(
                environ={"HOME": str(root)}, expanded_home=str(root), platform="linux"
            )
            self.assertTrue(candidates)
            self.assertEqual(before, set(root.iterdir()))

    def test_packaged_path_never_overlaps_any_gtk_candidate(self):
        cases = (
            ("linux", {"XDG_DATA_HOME": "/safe/xdg", "HOME": "/safe/home"}, None),
            ("linux", {"HOME": "/safe/home"}, "/safe/home"),
            ("win32", {"LOCALAPPDATA": "C:/local", "APPDATA": "C:/roaming"}, "C:/home"),
        )
        for platform, environ, home in cases:
            with self.subTest(platform=platform, environ=environ):
                packaged = packaged_qt_database_path(
                    environ=environ, platform=platform, home=home
                ).resolve()
                legacy = legacy_database_candidates(
                    environ=environ, platform=platform, expanded_home=home
                )
                self.assertNotIn(packaged, legacy)

    def test_windows_candidates_use_only_appdata_or_expanded_home(self):
        project = Path(__file__).resolve().parents[1] / "utility_tracker.db"
        temporary = Path(tempfile.gettempdir()) / "utilitytracker" / "utility_tracker.db"
        environment = {
            "APPDATA": "C:/appdata",
            "USERPROFILE": "C:/userprofile",
            "HOME": "C:/home",
            "HOMEDRIVE": "D:",
            "HOMEPATH": "\\profile",
        }
        self.assertEqual(
            {Path("C:/appdata/utilitytracker/utility_tracker.db").resolve(), project, temporary.resolve()},
            set(legacy_database_candidates(environ=environment, platform="win32", expanded_home="C:/expanded")),
        )
        environment.pop("APPDATA")
        self.assertEqual(
            {Path("C:/expanded/utilitytracker/utility_tracker.db").resolve(), project, temporary.resolve()},
            set(legacy_database_candidates(environ=environment, platform="win32", expanded_home="C:/expanded")),
        )
        literal = legacy_database_candidates(environ={}, platform="win32", expanded_home="~")
        self.assertIn(
            (Path("~") / "utilitytracker" / "utility_tracker.db").expanduser().resolve(),
            literal,
        )

    def test_normalization_turns_path_resolution_failures_into_path_errors(self):
        with patch("qt_storage.packaged_qt_database_path", side_effect=OSError):
            with self.assertRaises(PackagedDataPathError):
                _normalize_packaged_database_path()
        with patch("pathlib.Path.resolve", side_effect=RuntimeError):
            with self.assertRaises(PackagedDataPathError):
                _normalize_packaged_database_path(Path("/safe/database.sqlite3"))

    def test_packaged_open_normalizes_once_before_constructing_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "utility_tracker.db"
            original_resolve = Path.resolve
            with patch.object(
                Path, "resolve", autospec=True, side_effect=original_resolve
            ) as resolve, patch("qt_storage.legacy_database_candidates", return_value=()), patch(
                "qt_storage._PackagedQtWriterLock"
            ) as lock, patch("qt_storage.db.init_db"):
                with open_packaged_qt_database(database):
                    pass
            self.assertEqual(1, resolve.call_count)
            lock.assert_called_once_with(database.resolve())


@unittest.skipUnless(os.name == "posix", "fcntl lock is a POSIX gate")
class PackagedQtDatabaseTests(unittest.TestCase):
    def test_packaged_initialization_and_workflow_share_the_kyiv_clock_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "utility_tracker.db"
            clock = MagicMock(side_effect=[
                datetime(2027, 1, 1, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
                datetime(2027, 1, 2, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
            ])
            with open_packaged_qt_database(database, clock=clock) as runtime:
                desktop = build_desktop_application(
                    runtime.connection_factory, clock=clock,
                )
                with runtime.connection_factory() as connection:
                    periods = {row[0] for row in connection.execute(
                        "SELECT effective_from FROM tariff_rates"
                    )}
                self.assertEqual("2027-01", desktop.workflows.dashboard().period)
        self.assertEqual(set(), periods)
        self.assertEqual(2, clock.call_count)

    def test_fresh_database_remains_seed_free_and_lock_lives_through_context(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "data" / "utility_tracker.db"
            with open_packaged_qt_database(database) as runtime:
                with runtime.connection_factory() as connection:
                    self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM utility_services").fetchone()[0])
                    self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM periods").fetchone()[0])
                    self.assertEqual(21, connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])
                with self.assertRaises(PackagedDatabaseContentionError):
                    _PackagedQtWriterLock(database).acquire()
                with runtime.connection_factory() as connection:
                    connection.execute("CREATE TABLE user_marker (value TEXT)")
                    connection.execute("INSERT INTO user_marker VALUES ('persisted')")
                    connection.commit()
            with open_packaged_qt_database(database) as runtime:
                with runtime.connection_factory() as connection:
                    self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM utility_services").fetchone()[0])
                    self.assertEqual(
                        "persisted",
                        connection.execute("SELECT value FROM user_marker").fetchone()[0],
                    )

    def test_initialization_failure_releases_lock_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "utility_tracker.db"
            with patch("qt_storage.db.init_db", side_effect=sqlite3.DatabaseError("broken")):
                with self.assertRaisesRegex(Exception, "Cannot initialize"):
                    with open_packaged_qt_database(database):
                        pass
            with open_packaged_qt_database(database):
                pass

    def test_fresh_packaged_database_does_not_open_existing_gtk_user_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "data" / "utilitytracker" / "utility_tracker.db"
            legacy.parent.mkdir(parents=True)
            with sqlite3.connect(legacy) as connection:
                connection.execute("CREATE TABLE gtk_user_rows (value TEXT)")
                connection.execute("INSERT INTO gtk_user_rows VALUES ('legacy')")
            packaged = root / "data" / "utilitytracker-qt" / "utility_tracker.db"
            with open_packaged_qt_database(packaged) as runtime:
                self.assertEqual(packaged.resolve(), runtime.path)
                with runtime.connection_factory() as connection:
                    self.assertIsNone(connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE name = 'gtk_user_rows'"
                    ).fetchone())

    def test_symlinked_packaged_database_to_gtk_candidate_fails_before_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "gtk.sqlite3"
            alias = root / "utility_tracker.db"
            with sqlite3.connect(legacy) as connection:
                connection.execute("CREATE TABLE gtk_rows (value TEXT)")
                connection.execute("INSERT INTO gtk_rows VALUES ('keep')")
            alias.symlink_to(legacy)
            with patch("qt_storage.legacy_database_candidates", return_value=(legacy.resolve(),)), patch(
                "qt_storage._PackagedQtWriterLock"
            ) as lock, patch("qt_storage.db.init_db") as init:
                with self.assertRaises(PackagedDataPathError):
                    with open_packaged_qt_database(alias):
                        pass
            lock.assert_not_called()
            init.assert_not_called()
            with sqlite3.connect(legacy) as connection:
                self.assertEqual(
                    "keep", connection.execute("SELECT value FROM gtk_rows").fetchone()[0]
                )

    def test_legacy_candidate_enumeration_errors_are_safe_path_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "utility_tracker.db"
            for error in (OSError(), RuntimeError()):
                with self.subTest(error=type(error).__name__), patch(
                    "qt_storage.legacy_database_candidates", side_effect=error
                ), patch("qt_storage._PackagedQtWriterLock") as lock, patch(
                    "qt_storage.db.init_db"
                ) as init:
                    with self.assertRaises(PackagedDataPathError):
                        with open_packaged_qt_database(database):
                            pass
                    lock.assert_not_called()
                    init.assert_not_called()


class PreviewSafetyTests(unittest.TestCase):
    def test_preview_backup_rejects_packaged_and_every_legacy_candidate_before_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            source.touch()
            protected = root / "protected.sqlite3"
            candidates = (root / "gtk-user.sqlite3", root / "gtk-project.sqlite3")
            with patch("qt_storage.packaged_qt_database_path", return_value=protected), patch(
                "qt_storage.legacy_database_candidates", return_value=candidates
            ):
                with self.assertRaisesRegex(ValueError, "production"):
                    validate_preview_backup_paths(str(source), str(protected))
                for candidate in candidates:
                    with self.subTest(candidate=candidate):
                        with self.assertRaisesRegex(ValueError, "production"):
                            validate_preview_backup_paths(str(candidate), str(source))
                        with self.assertRaisesRegex(ValueError, "production"):
                            validate_preview_backup_paths(str(source), str(candidate))

    def test_preview_cli_never_starts_backup_when_validation_rejects(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            protected = root / "gtk.sqlite3"
            with patch("qt_storage.packaged_qt_database_path", return_value=root / "qt.sqlite3"), patch(
                "qt_storage.legacy_database_candidates", return_value=(protected,)
            ), patch("app_qt.create_verified_database_backup_canonical") as backup:
                with self.assertRaises(SystemExit):
                    app_qt.main([
                        "--database", str(root / "preview.sqlite3"),
                        "--prepare-preview-from", str(protected),
                    ])
                backup.assert_not_called()

    def test_canonical_preview_backup_paths_are_resolved_once_then_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            destination = root / "preview.sqlite3"
            with sqlite3.connect(source) as connection:
                connection.execute("CREATE TABLE facts (value TEXT)")
            original_resolve = Path.resolve
            with patch.object(
                Path, "resolve", autospec=True, side_effect=original_resolve
            ) as resolve:
                canonical_source, canonical_destination = validate_preview_database_paths(
                    source, destination, ()
                )
                create_verified_database_backup_canonical(
                    canonical_source, canonical_destination
                )
            self.assertEqual(2, resolve.call_count)

    def test_preview_path_uses_the_validator_return_value_directly(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            requested = Path(directory) / "preview.sqlite3"
            requested.touch()
            canonical = Path(directory) / "canonical.sqlite3"
            with patch(
                "database_safety.validate_preview_database_path",
                return_value=canonical,
            ):
                self.assertIs(canonical, app_qt.preview_database_path(str(requested), canonical))

    def test_preview_requested_path_is_resolved_once_with_real_validator(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            requested = Path(directory) / "preview.sqlite3"
            requested.touch()
            protected = Path(directory) / "protected.sqlite3"
            original_resolve = Path.resolve
            with patch.object(
                Path, "resolve", autospec=True, side_effect=original_resolve
            ) as resolve:
                result = app_qt.preview_database_path(str(requested), protected)
            requested_resolves = [
                call for call in resolve.call_args_list if call.args[0] == requested
            ]
            self.assertEqual(1, len(requested_resolves))
            self.assertEqual(requested.resolve(), result)

    def test_preview_validation_enumerates_gtk_candidates_without_resolving_gtk_storage(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            preview = root / "preview.sqlite3"
            packaged = root / "packaged.sqlite3"
            legacy = root / "gtk.sqlite3"
            preview.touch()
            packaged.touch()
            legacy.touch()
            with patch("app_qt.packaged_qt_database_path", return_value=packaged), patch(
                "app_qt.legacy_database_candidates", return_value=(legacy,)
            ), patch(
                "app_qt.working_database_path",
                side_effect=AssertionError("GTK storage resolver called"),
            ):
                self.assertEqual(preview.resolve(), app_qt.preview_database_path(str(preview)))
                for protected in (packaged, legacy):
                    with self.subTest(protected=protected):
                        with self.assertRaisesRegex(ValueError, "production"):
                            app_qt.preview_database_path(str(protected))

    def test_preview_cli_passes_validator_paths_directly_to_canonical_backup(self):
        import app_qt

        source = Path("/canonical/source.sqlite3")
        destination = Path("/canonical/preview.sqlite3")
        with patch(
            "qt_storage.validate_preview_database_paths",
            return_value=(source, destination),
        ), patch("app_qt.create_verified_database_backup_canonical", return_value=destination) as backup:
            self.assertEqual(
                0,
                app_qt.main([
                    "--database", "preview.sqlite3",
                    "--prepare-preview-from", "source.sqlite3",
                ]),
            )
            backup.assert_called_once_with(source, destination)


class PackagedQtEntrypointTests(unittest.TestCase):
    def test_lock_probe_holds_real_packaged_storage_without_starting_qt(self):
        import app_qt

        runtime = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = runtime
        with patch("app_qt.open_packaged_qt_database", return_value=context), patch(
            "app_qt.time.sleep"
        ) as sleep:
            self.assertEqual(0, app_qt.main(["--lock-probe", "0.01"]))
        context.__enter__.assert_called_once_with()
        context.__exit__.assert_called_once_with(None, None, None)
        sleep.assert_called_once_with(0.01)

    def test_typed_startup_errors_show_distinct_safe_guidance(self):
        import app_qt

        cases = (
            (PackagedDataPathError("x"), "A supported durable data location is required. Check XDG_DATA_HOME, HOME, or LOCALAPPDATA."),
            (PackagedDatabaseDirectoryError("x"), "The durable data directory cannot be created. Check its permissions and available storage."),
            (PackagedDatabaseContentionError("x"), "The packaged database is already open. Close the other UtilityTracker window and try again."),
            (PackagedDatabaseLockError("x"), "The packaged database lock cannot be used. Check directory permissions and try again."),
            (PackagedDatabaseInitializationError("x"), "The packaged database cannot be initialized. Check its integrity and available storage."),
        )
        for error, expected in cases:
            with self.subTest(error=type(error).__name__), patch(
                "app_qt.open_packaged_qt_database", side_effect=error
            ), patch("app_qt.create_qt_application") as create_application, patch(
                "app_qt.QMessageBox.critical"
            ) as critical:
                self.assertEqual(1, app_qt.main([]))
                create_application.assert_called_once()
                critical.assert_called_once_with(
                    None, "UtilityTracker storage unavailable", expected
                )


class LocalQtEntrypointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = patch.dict(os.environ, {"XDG_STATE_HOME": temporary.name})
        state.start()
        self.addCleanup(state.stop)

    def test_location_errors_are_shown_and_open_nothing(self):
        import app_qt

        with patch("app_qt.working_database_path", side_effect=OSError("data unavailable")), patch(
            "app_qt.create_qt_application"
        ), patch("app_qt.QMessageBox.critical") as critical, patch(
            "app_qt.build_desktop_application"
        ) as build, patch("app_qt.QtInitialConfiguration") as wizard:
            self.assertEqual(1, app_qt.main(["--local-database"]))
        critical.assert_called_once_with(None, "UtilityTracker storage unavailable", "data unavailable")
        build.assert_not_called()
        wizard.assert_not_called()

    def test_local_mode_uses_shared_writer_lock_for_the_event_loop(self):
        import app_qt

        database = Path("/safe/gtk/utility_tracker.db")
        application = MagicMock()
        application.exec.return_value = 0
        desktop = MagicMock(workflows="workflows")
        shell = MagicMock()
        lock = MagicMock()
        lock.__enter__.return_value = lock
        with patch("app_qt.working_database_path", return_value=database), patch(
            "app_qt.DatabaseWriterLock", return_value=lock
        ) as writer_lock, patch("app_qt.create_qt_application", return_value=application), patch(
            "app_qt._application_icon"
        ), patch("app_qt.os.path.lexists", return_value=True), patch(
            "app_qt.build_desktop_application", return_value=desktop
        ), patch("app_qt.QtShell", return_value=shell) as window, patch(
            "app_qt.db.database_origin", return_value=db.CATALOGUE_DATABASE_ORIGIN
        ), patch(
            "app_qt.open_packaged_qt_database"
        ) as packaged:
            self.assertEqual(0, app_qt.main(["--local-database"]))
        writer_lock.assert_called_once_with(database)
        window.assert_called_once_with("workflows", catalogue_only=True)
        packaged.assert_not_called()
        application.exec.assert_called_once_with()
        shell.show.assert_called_once_with()

    def test_existing_local_database_keeps_lock_until_event_loop_returns(self):
        import app_qt

        events = []
        database = Path("/safe/gtk/utility_tracker.db")

        class Lock:
            def __enter__(self):
                events.append("enter")
                return self

            def __exit__(self, *_):
                events.append("exit")

        application = MagicMock()

        def execute():
            events.append("exec")
            self.assertEqual(["enter", "exec"], events)
            return 0

        application.exec.side_effect = execute
        desktop = MagicMock(workflows="workflows")
        with patch("app_qt.working_database_path", return_value=database), patch(
            "app_qt.DatabaseWriterLock", return_value=Lock()
        ), patch("app_qt.create_qt_application", return_value=application), patch(
            "app_qt._application_icon"
        ), patch("app_qt.os.path.lexists", return_value=True), patch(
            "app_qt.build_desktop_application", return_value=desktop
        ), patch("app_qt.QtShell"), patch("app_qt.db.database_origin"):
            self.assertEqual(0, app_qt.main(["--local-database"]))
        self.assertEqual(["enter", "exec", "exit"], events)

    def test_local_onboarding_promotes_lock_before_event_loop_releases(self):
        import app_qt

        events = []
        database = Path("/safe/gtk/utility_tracker.db")

        class Lock:
            def __enter__(self):
                events.append("enter")
                return self

            def promote(self):
                events.append("promote")

            def __exit__(self, *_):
                events.append("exit")

        class Wizard:
            instance: "Wizard | None" = None

            def __init__(self, workflow, complete, cancel):
                del workflow, cancel
                self.complete = complete
                Wizard.instance = self

            def show(self):
                events.append("wizard")

            def close(self):
                events.append("close")

        application = MagicMock()

        def execute():
            events.append("exec")
            wizard = Wizard.instance
            if wizard is None:
                raise AssertionError("wizard was not created")
            wizard.complete()
            self.assertEqual(
                ["enter", "wizard", "exec", "close", "promote"], events
            )
            return 0

        application.exec.side_effect = execute
        desktop = MagicMock(workflows="workflows")
        with patch("app_qt.working_database_path", return_value=database), patch(
            "app_qt.DatabaseWriterLock", return_value=Lock()
        ), patch("app_qt.create_qt_application", return_value=application), patch(
            "app_qt._application_icon"
        ), patch("app_qt.os.path.lexists", return_value=False), patch(
            "app_qt.QtInitialConfiguration", Wizard), patch(
            "app_qt.build_desktop_application", return_value=desktop
        ), patch("app_qt.QtShell"):
            self.assertEqual(0, app_qt.main(["--local-database"]))
        self.assertEqual(
            ["enter", "wizard", "exec", "close", "promote", "exit"], events
        )

    def test_local_contention_shows_gui_guidance_and_returns_nonzero(self):
        import app_qt

        database = Path("/safe/gtk/utility_tracker.db")
        events = []
        application = MagicMock()
        with patch("app_qt.working_database_path", return_value=database), patch(
            "app_qt.DatabaseWriterLock", side_effect=DatabaseWriterLockError("busy")
        ), patch("app_qt.create_qt_application", side_effect=lambda *_: events.append("app") or application), patch(
            "app_qt.QMessageBox.critical", side_effect=lambda *_: events.append("critical")
        ) as critical:
            self.assertEqual(1, app_qt.main(["--local-database"]))
        self.assertEqual(["app", "critical"], events)
        critical.assert_called_once_with(
            None,
            "UtilityTracker database already in use",
            "This database is already used by another UtilityTracker window. "
            "Close the running GTK or Qt window and retry.",
        )

    def test_preview_rejects_legacy_gtk_database_candidates(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "utility_tracker.db"
            legacy.touch()
            with patch(
                "app_qt.packaged_qt_database_path", return_value=Path(directory) / "qt.db"
            ), patch("app_qt.legacy_database_candidates", return_value=(legacy,)), patch(
                "app_qt.working_database_path",
                side_effect=AssertionError("GTK storage resolver called"),
            ):
                with self.assertRaisesRegex(ValueError, "production"):
                    app_qt.preview_database_path(str(legacy))

    def test_local_mode_rejects_every_operational_mode_before_side_effects(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            preview = root / "preview.sqlite3"
            preview.touch()
            source = root / "source.sqlite3"
            with sqlite3.connect(source) as connection:
                connection.execute("CREATE TABLE facts (value TEXT)")
            destination = root / "destination.sqlite3"
            cases = (
                (
                    ("--database", str(preview)),
                    "--local-database cannot be used with --database",
                ),
                (("--lock-probe", "0"), "--local-database cannot be used with --lock-probe"),
                (("--gui-probe", "0"), "--local-database cannot be used with --gui-probe"),
                (("--timezone-probe",), "--local-database cannot be used with --timezone-probe"),
                (
                    (
                        "--database", str(destination),
                        "--prepare-preview-from", str(source),
                    ),
                    "--local-database cannot be used with --database, --prepare-preview-from",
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


@unittest.skipUnless(os.name == "posix", "fcntl lock is a POSIX gate")
class LocalQtSharedLockMatrixTests(unittest.TestCase):
    def test_gtk_lock_blocks_qt_local_startup(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "utility_tracker.db"
            database.touch()
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}), patch(
                "app_qt.working_database_path", return_value=database
            ), patch("app_qt.create_qt_application"), patch("app_qt.QMessageBox.critical") as critical:
                with DatabaseWriterLock(database):
                    self.assertEqual(1, app_qt.main(["--local-database"]))
            critical.assert_called_once()
            self.assertEqual("UtilityTracker database already in use", critical.call_args.args[1])

    def test_qt_local_lock_blocks_qt_and_gtk_contenders(self):
        import app_qt

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "utility_tracker.db"
            database.touch()
            application = MagicMock()
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}), patch(
                "app_qt.working_database_path", return_value=database
            ), patch("app_qt.create_qt_application", return_value=application), patch(
                "app_qt._application_icon"
            ), patch("app_qt.build_desktop_application", return_value=MagicMock(workflows="workflows")), patch(
                "app_qt.QtShell"
            ), patch("app_qt.QMessageBox.critical") as critical:
                def execute():
                    self.assertEqual(1, app_qt.main(["--local-database"]))
                    with self.assertRaises(DatabaseWriterLockError):
                        with DatabaseWriterLock(database):
                            pass
                    return 0

                application.exec.side_effect = execute
                self.assertEqual(0, app_qt.main(["--local-database"]))
            critical.assert_called_once()
