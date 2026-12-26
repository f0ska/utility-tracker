import errno
import os
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import db
from adapters.onboarding_sqlite import (
    OnboardingCleanupWarning,
    OnboardingPersistenceError,
    SQLiteCatalogueInitialConfiguration,
)


class InitialConfigurationTests(unittest.TestCase):
    @staticmethod
    def provision(target):
        return SQLiteCatalogueInitialConfiguration(target).complete()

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

            with patch("adapters.onboarding_sqlite.os.unlink", unlink), warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                self.assertEqual(target, self.provision(target))
            self.assertTrue(target.is_file())
            self.assertEqual(1, len(calls))
            self.assertTrue(any(item.category is OnboardingCleanupWarning for item in captured))
            self.assertEqual(0o600, calls[0].stat().st_mode & 0o777)

    def test_prepublication_link_failure_cleans_staging_and_target_stays_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"

            def fail_link(source, destination):
                raise OSError("injected publication failure")

            with patch("database_safety.os.link", fail_link), self.assertRaises(OnboardingPersistenceError):
                self.provision(target)
            self.assertFalse(os.path.lexists(target))
            self.assertEqual([], list(Path(directory).iterdir()))

    @unittest.skipUnless(sys.platform == "linux", "Linux no-replace rename")
    def test_first_database_appears_on_a_drive_without_hard_links(self):
        with (
            tempfile.TemporaryDirectory() as directory, warnings.catch_warnings(),
            patch("os.link", side_effect=OSError(errno.EPERM, "no hardlinks")),
        ):
            warnings.simplefilter("error")
            target = Path(directory) / "utility.sqlite"
            self.assertEqual(target, self.provision(target))
            self.assertEqual(db.CATALOGUE_DATABASE_ORIGIN, db.database_origin(target))
            self.assertEqual([target], list(Path(directory).iterdir()))

    def test_chmod_and_cleanup_failures_are_typed_and_preserve_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with patch("adapters.onboarding_sqlite.os.chmod", side_effect=OSError("chmod")), \
                    self.assertRaises(OnboardingPersistenceError):
                self.provision(target)
            self.assertFalse(os.path.lexists(target))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with patch("adapters.onboarding_sqlite.os.unlink", side_effect=OSError("unlink")), \
                    patch("database_safety.os.link", side_effect=OSError("link")), \
                    self.assertRaisesRegex(OnboardingPersistenceError, "прибрати"):
                self.provision(target)
            self.assertFalse(os.path.lexists(target))

    def test_competing_publication_has_one_winner_without_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            barrier = threading.Barrier(2)
            results = []
            link = os.link

            def racing_link(source, destination):
                barrier.wait(timeout=5)
                link(source, destination)

            def provision():
                try:
                    result = self.provision(target)
                    results.append(("success", result))
                except OnboardingPersistenceError:
                    results.append(("existing", None))

            first = threading.Thread(target=provision)
            second = threading.Thread(target=provision)
            with patch("database_safety.os.link", racing_link):
                first.start()
                second.start()
                first.join()
                second.join()
            self.assertEqual(["existing", "success"], sorted(item[0] for item in results))
            self.assertEqual(db.CATALOGUE_DATABASE_ORIGIN, db.database_origin(target))
            self.assertEqual([target], list(Path(directory).iterdir()))
