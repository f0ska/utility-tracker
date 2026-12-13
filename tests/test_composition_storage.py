import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import db
from application.composition import build_desktop_application, build_desktop_workflow


class DefaultCompositionStorageTests(unittest.TestCase):
    def _database_state(self, connection):
        tables = [row[0] for row in connection.execute("""
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            ORDER BY name
        """)]
        return {
            table: tuple(sorted(
                (tuple(row) for row in connection.execute(f"SELECT * FROM {table}")),
                key=repr,
            ))
            for table in tables
        }

    def test_new_desktop_stores_remain_seed_free_after_reopening(self):
        for builder in (build_desktop_workflow, build_desktop_application):
            with self.subTest(builder=builder.__name__), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "desktop.sqlite3"
                builder(database=target)
                builder(database=target)
                with db.get_connection(target) as connection:
                    for table in ("readings", "tariffs", "accounts", "utility_services", "tariff_rates"):
                        self.assertEqual(0, connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], table)
                    self.assertEqual("1", connection.execute(
                        "SELECT value FROM normalized_state WHERE key='authoritative'"
                    ).fetchone()[0])

    def test_interrupted_fresh_schema_can_retry_without_seeding(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "desktop.sqlite3"
            with patch("db_migrations._upgrade_schema", side_effect=RuntimeError("injected failure")):
                with self.assertRaisesRegex(RuntimeError, "injected failure"):
                    build_desktop_workflow(database=target)
            with db.get_connection(target) as connection:
                self.assertEqual({}, self._database_state(connection))
            build_desktop_workflow(database=target)
            with db.get_connection(target) as connection:
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM utility_services").fetchone()[0])

    def test_workflow_uses_the_original_clock_after_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            clock = Mock(side_effect=[
                datetime(2026, 7, 22, 12, 0), datetime(2026, 8, 2, 12, 0),
            ])
            desktop = build_desktop_application(database=database, clock=clock)
            self.assertEqual("2026-08", desktop.workflows.dashboard().period)
            self.assertEqual(2, clock.call_count)

    def test_authoritative_database_keeps_its_initial_tariff_period(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            db.init_db(database, now=datetime(2026, 7, 22, 12, 0))
            build_desktop_workflow(database=database)
            with db.get_connection(database) as connection:
                before = self._database_state(connection)
            build_desktop_workflow(
                database=database,
                clock=lambda: datetime(2026, 8, 2, 12, 0),
            )
            with db.get_connection(database) as connection:
                after = self._database_state(connection)
                periods = [row[0] for row in connection.execute(
                    "SELECT effective_from FROM tariff_rates ORDER BY effective_from"
                )]
        self.assertEqual(before, after)
        self.assertEqual(["2026-06-01"] * 8, periods)


class PackageImportTests(unittest.TestCase):
    def run_script(self, script):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_both_storage_import_orders(self):
        for script in (
            'import adapters.sqlite_metering; import application.composition',
            'import application.household_storage; import adapters.sqlite_metering',
        ):
            with self.subTest(script=script):
                self.run_script(script)

    def test_lazy_exports_preserve_identity_and_public_population(self):
        self.run_script('''
import sys
import application
import application.household_storage
import application.desktop.metering_contract
import application.desktop.metering_workflow
assert 'application.composition' not in sys.modules
expected = {'ActionKey', 'ActionTone', 'DesktopApplication', 'DesktopWorkflow',
'DesktopBillingWorkflows', 'DesktopPeriodWorkflows', 'DesktopReadWorkflows',
'DesktopWorkflows', 'DesktopWorkflowError',
'RefreshTarget', 'ReminderTone', 'RowRole', 'StatusTone',
'ValidationError', 'build_desktop_application', 'build_desktop_workflow',
'OnboardingError'}
assert set(application.__all__) == expected
from application import DesktopApplication, build_desktop_application, build_desktop_workflow
from application import composition
namespace = {}
exec('from application import *', namespace)
for name in ('DesktopApplication', 'build_desktop_application', 'build_desktop_workflow'):
    assert getattr(application, name) is getattr(composition, name)
    assert namespace[name] is getattr(composition, name)
try:
    application.unknown_export
except AttributeError:
    pass
else:
    raise AssertionError('unknown export accepted')
''')
