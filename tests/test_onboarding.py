import os
import sqlite3
import tempfile
import threading
import unittest
import warnings
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import db
from adapters.onboarding_sqlite import (
    OnboardingCleanupWarning,
    OnboardingPersistenceError,
    SQLiteInitialConfiguration,
)
from application.composition import build_desktop_application
from application.onboarding import (
    CompleteInitialConfiguration,
    OnboardingError,
    OnboardingWorkflow,
)
from core.service_presets import BUILT_IN_PRESETS, PresetRegistry


class InitialConfigurationTests(unittest.TestCase):
    def provision(self, target, selected=("gas",), accounts=None):
        return OnboardingWorkflow(SQLiteInitialConfiguration(target)).complete(
            CompleteInitialConfiguration(selected, accounts or {"gas": " 123 "})
        )

    def test_provisioning_materializes_catalog_without_financial_history(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            self.provision(target)
            with sqlite3.connect(target) as conn:
                self.assertEqual(
                    [("electricity", 0), ("gas", 1), ("gas_dist", 0), ("water", 0), ("garbage", 0)],
                    conn.execute("SELECT key, active FROM utility_services ORDER BY sort_order").fetchall(),
                )
                self.assertEqual("123", conn.execute("SELECT account_number FROM utility_services WHERE key = 'gas'").fetchone()[0])
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM periods").fetchone()[0])
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM charges").fetchone()[0])
                self.assertEqual(5, conn.execute("SELECT COUNT(*) FROM utility_services").fetchone()[0])
                self.assertEqual(4, conn.execute("SELECT COUNT(*) FROM meter_channels").fetchone()[0])
                self.assertEqual(8, conn.execute("SELECT COUNT(*) FROM tariff_components").fetchone()[0])
                self.assertEqual(8, conn.execute("SELECT COUNT(*) FROM tariff_rates").fetchone()[0])
                self.assertEqual(1, conn.execute("SELECT COUNT(*) FROM quantity_defaults").fetchone()[0])
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM meter_readings").fetchone()[0])
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0])
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM account_balance_adjustments").fetchone()[0])
                self.assertEqual("initial_configuration", db.database_origin(target))
                self.assertEqual("1", conn.execute("SELECT value FROM normalized_state WHERE key = 'preset_version:gas'").fetchone()[0])

    def test_default_now_preserves_one_argument_initializer_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            calls = []

            def initialize(staging):
                calls.append(Path(staging))
                db.init_db(staging)

            OnboardingWorkflow(SQLiteInitialConfiguration(
                target, init_database=initialize,
            )).complete(CompleteInitialConfiguration(("gas",), {"gas": "123"}))
        self.assertEqual(1, len(calls))

    def test_provisioning_uses_supplied_kyiv_instant_for_seed_and_dynamic_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            initialization_now = datetime(2027, 1, 1, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv"))
            OnboardingWorkflow(SQLiteInitialConfiguration(
                target, now=initialization_now,
            )).complete(CompleteInitialConfiguration(("gas",), {"gas": "123"}))
            with sqlite3.connect(target) as conn:
                periods = {row[0] for row in conn.execute(
                    "SELECT effective_from FROM tariff_rates"
                )}
            desktop = build_desktop_application(
                db.connection_factory(target),
                clock=lambda: datetime(2027, 1, 2, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
            )
            self.assertEqual({"2026-12-01"}, periods)
            self.assertEqual("2026-12", desktop.workflows.period_form().period)

    def test_rejects_empty_unknown_and_unselected_account_input(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow = OnboardingWorkflow(SQLiteInitialConfiguration(Path(directory) / "utility.sqlite"))
            with self.assertRaises(OnboardingError):
                workflow.complete(CompleteInitialConfiguration((), {}))
            with self.assertRaises(OnboardingError):
                workflow.complete(CompleteInitialConfiguration(("missing",), {}))
            with self.assertRaises(OnboardingError):
                workflow.complete(CompleteInitialConfiguration(("gas",), {"water": "7"}))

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

    def test_partial_configuration_failure_cleans_staging_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"

            def fail_after_partial_write(connection):
                self.assertEqual(1, connection.execute(
                    "SELECT active FROM utility_services WHERE key = 'gas'"
                ).fetchone()[0])
                raise sqlite3.DatabaseError("injected configuration failure")

            workflow = OnboardingWorkflow(SQLiteInitialConfiguration(
                target, after_configuration=fail_after_partial_write,
            ))
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(CompleteInitialConfiguration(("gas",), {}))
            self.assertFalse(os.path.lexists(target))
            self.assertEqual([], [path for path in Path(directory).iterdir() if path != target])
            self.provision(target)
            self.assertTrue(target.is_file())

    def test_successful_publication_survives_staging_cleanup_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            calls = []

            def unlink(path):
                calls.append(Path(path))
                raise OSError("injected cleanup failure")

            workflow = OnboardingWorkflow(SQLiteInitialConfiguration(target, unlink=unlink))
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                self.assertEqual(target, workflow.complete(CompleteInitialConfiguration(("water",), {})))
            self.assertTrue(target.is_file())
            self.assertEqual(1, len(calls))
            self.assertTrue(any(item.category is OnboardingCleanupWarning for item in captured))
            self.assertEqual(0o600, calls[0].stat().st_mode & 0o777)

    def test_prepublication_link_failure_cleans_staging_and_target_stays_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"

            def fail_link(source, destination):
                raise OSError("injected publication failure")

            workflow = OnboardingWorkflow(SQLiteInitialConfiguration(target, link=fail_link))
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(CompleteInitialConfiguration(("gas",), {}))
            self.assertFalse(os.path.lexists(target))
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_chmod_and_cleanup_failures_are_typed_and_preserve_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with self.assertRaises(OnboardingPersistenceError):
                OnboardingWorkflow(SQLiteInitialConfiguration(
                    target, chmod=lambda path, mode: (_ for _ in ()).throw(OSError("chmod")),
                )).complete(CompleteInitialConfiguration(("gas",), {}))
            self.assertFalse(os.path.lexists(target))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            with self.assertRaisesRegex(OnboardingPersistenceError, "прибрати"):
                OnboardingWorkflow(SQLiteInitialConfiguration(
                    target,
                    link=lambda source, destination: (_ for _ in ()).throw(OSError("link")),
                    unlink=lambda path: (_ for _ in ()).throw(OSError("unlink")),
                )).complete(CompleteInitialConfiguration(("gas",), {}))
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
                    result = OnboardingWorkflow(SQLiteInitialConfiguration(
                        target, link=racing_link,
                    )).complete(CompleteInitialConfiguration((key,), {}))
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
                    "SELECT SUM(active) FROM utility_services"
                ).fetchone()[0])
            self.assertEqual([target], list(Path(directory).iterdir()))

    def test_shared_account_validation_and_existing_provenance_is_immutable(self):
        gas = BUILT_IN_PRESETS.get("gas")
        shared = replace(gas, key="gas_copy", title="Gas copy")
        valid = PresetRegistry((gas, shared))
        self.assertEqual("gas_copy", valid.get("gas_copy").key)
        incompatible = replace(shared, reading_account_key="different")
        with self.assertRaisesRegex(ValueError, "shared account"):
            PresetRegistry((gas, incompatible))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            self.provision(target)
            newer = PresetRegistry(tuple(
                replace(preset, version=2) if preset.key == "gas" else preset
                for preset in BUILT_IN_PRESETS.all()
            ))
            workflow = OnboardingWorkflow(SQLiteInitialConfiguration(target), newer)
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(CompleteInitialConfiguration(("gas",), {}))
            with sqlite3.connect(target) as conn:
                self.assertEqual("1", conn.execute(
                    "SELECT value FROM normalized_state WHERE key = 'preset_version:gas'"
                ).fetchone()[0])

    def test_empty_optional_account_is_normalized_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "utility.sqlite"
            OnboardingWorkflow(SQLiteInitialConfiguration(target)).complete(
                CompleteInitialConfiguration(("water",), {"water": "   "})
            )
            with sqlite3.connect(target) as conn:
                self.assertEqual("", conn.execute(
                    "SELECT account_number FROM utility_services WHERE key = 'water'"
                ).fetchone()[0])
