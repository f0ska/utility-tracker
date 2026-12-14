import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import db
from composition import build_desktop_application, build_desktop_workflow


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
            'import adapters.sqlite_metering; import composition',
            'import composition; import adapters.sqlite_metering',
            'import application.household_storage; import adapters.sqlite_metering',
        ):
            with self.subTest(script=script):
                self.run_script(script)

    def test_application_exports_remain_independent_of_composition(self):
        for definitions_first in (False, True):
            for access in ('named', 'attribute', 'star'):
                with self.subTest(definitions_first=definitions_first, access=access):
                    self.run_script(f'''
import importlib
import sys

import application

owners = {{
    'application.desktop.interfaces': {{
        'DesktopBillingWorkflows', 'DesktopPeriodWorkflows', 'DesktopReadWorkflows', 'DesktopWorkflows',
    }},
    'application.desktop.workflow': {{
        'ActionKey', 'ActionTone', 'DesktopWorkflow', 'DesktopWorkflowError', 'RefreshTarget',
        'ReminderTone', 'RowRole', 'StatusTone', 'ValidationError',
    }},
    'application.onboarding': {{'OnboardingError'}},
}}
expected = set().union(*owners.values())
assert set(application.__all__) == expected
assert len(application.__all__) == len(expected)

if {definitions_first!r}:
    for owner in owners:
        importlib.import_module(owner)
else:
    assert 'application.desktop' not in sys.modules

access = {access!r}
if access == 'attribute':
    exports = {{name: getattr(application, name) for name in expected}}
else:
    names = '*' if access == 'star' else ', '.join(sorted(expected))
    exports = {{}}
    exec('from application import ' + names, exports)
    assert set(exports) == expected | {{'__builtins__'}}

for owner, names in owners.items():
    canonical = importlib.import_module(owner)
    for name in names:
        assert exports[name] is getattr(application, name) is getattr(canonical, name), name
assert 'composition' not in sys.modules

import composition
moved = {{'DesktopApplication', 'build_desktop_application', 'build_desktop_workflow'}}
assert set(composition.__all__) == moved
for name in moved | {{'unknown_export'}}:
    try:
        getattr(application, name)
    except AttributeError as error:
        assert str(error) == f"module 'application' has no attribute {{name!r}}"
    else:
        raise AssertionError(f'unexpected application export: {{name}}')
''')
