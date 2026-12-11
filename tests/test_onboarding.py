import os
import sqlite3
import tempfile
import threading
import unittest
import warnings
from pathlib import Path

import db
from adapters.onboarding_sqlite import (
    OnboardingCleanupWarning,
    OnboardingPersistenceError,
    SQLiteHouseholdInitialConfiguration,
)
from application.onboarding import (
    CompleteHouseholdConfiguration,
    HouseholdInitialService,
    HouseholdOnboardingWorkflow,
)


class InitialConfigurationTests(unittest.TestCase):
    @staticmethod
    def command(name='Home'):
        return CompleteHouseholdConfiguration(name, '', '2026-01', (
            HouseholdInitialService('gas', 'Gas', rates=(('usage', '4'),)),
        ))

    def provision(self, target):
        return HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target)).complete(
            self.command()
        )

    def test_default_now_preserves_one_argument_initializer_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            calls = []

            def initialize(staging):
                calls.append(Path(staging))
                db.init_db(staging, desktop=True)

            HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(
                target, init_database=initialize,
            )).complete(self.command())
        self.assertEqual(1, len(calls))

    def test_existing_entry_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, create in (
                ("file.sqlite", lambda path: path.write_bytes(b"existing")),
                ("directory.sqlite", lambda path: path.mkdir()),
            ):
                target = Path(directory) / name
                create(target)
                with self.assertRaises(OnboardingPersistenceError):
                    self.provision(target)
            dangling = Path(directory) / "dangling.sqlite"
            os.symlink(Path(directory) / "missing.sqlite", dangling)
            with self.assertRaises(OnboardingPersistenceError):
                self.provision(dangling)

    def test_second_completion_is_rejected_and_markerless_database_is_existing(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            self.provision(target)
            with self.assertRaises(OnboardingPersistenceError):
                self.provision(target)
            existing = Path(directory) / "existing.sqlite"
            db.init_db(existing)
            self.assertEqual("pre_onboarding_or_unknown", db.database_origin(existing))

    def test_successful_publication_survives_staging_cleanup_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            calls = []

            def unlink(path):
                calls.append(Path(path))
                raise OSError("injected cleanup failure")

            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, unlink=unlink))
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                self.assertEqual(target, workflow.complete(self.command()))
            self.assertTrue(target.is_file())
            self.assertEqual(1, len(calls))
            self.assertTrue(any(item.category is OnboardingCleanupWarning for item in captured))
            self.assertEqual(0o600, calls[0].stat().st_mode & 0o777)

    def test_prepublication_link_failure_cleans_staging_and_target_stays_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"

            def fail_link(source, destination):
                raise OSError("injected publication failure")

            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, link=fail_link))
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(self.command())
            self.assertFalse(os.path.lexists(target))
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_chmod_and_cleanup_failures_are_typed_and_preserve_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with self.assertRaises(OnboardingPersistenceError):
                HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(
                    target, chmod=lambda path, mode: (_ for _ in ()).throw(OSError("chmod")),
                )).complete(self.command())
            self.assertFalse(os.path.lexists(target))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with self.assertRaisesRegex(OnboardingPersistenceError, "прибрати"):
                HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(
                    target,
                    link=lambda source, destination: (_ for _ in ()).throw(OSError("link")),
                    unlink=lambda path: (_ for _ in ()).throw(OSError("unlink")),
                )).complete(self.command())
            self.assertFalse(os.path.lexists(target))

    def test_competing_publication_has_one_winner_without_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            barrier = threading.Barrier(2)
            results = []

            def racing_link(source, destination):
                barrier.wait(timeout=5)
                os.link(source, destination)

            def provision(key):
                try:
                    result = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(
                        target, link=racing_link,
                    )).complete(self.command(key))
                    results.append(("success", result))
                except OnboardingPersistenceError:
                    results.append(("existing", None))

            first = threading.Thread(target=provision, args=("gas",))
            second = threading.Thread(target=provision, args=("water",))
            first.start()
            second.start()
            first.join()
            second.join()
            self.assertEqual(["existing", "success"], sorted(item[0] for item in results))
            with sqlite3.connect(target) as conn:
                self.assertEqual(1, conn.execute(
                    "SELECT count(*) FROM household_services"
                ).fetchone()[0])
            self.assertEqual([target], list(Path(directory).iterdir()))
