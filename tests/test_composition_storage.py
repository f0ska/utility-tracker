import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

import db
from application.composition import build_desktop_application, build_desktop_workflow
from core.households import HouseholdContext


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

    def test_default_builders_bind_one_selected_database_path(self):
        selected = Path("selected.sqlite3")
        factory = object()
        with patch("application.composition.SQLiteHouseholds.initialize"), patch("application.composition.SQLiteHouseholds.workspace_context", return_value=HouseholdContext("legacy", None, 0)), patch("application.composition.SQLiteMetering.initialize"), patch("db.init_db") as init, patch("db.connection_factory", return_value=factory) as connections:
            build_desktop_workflow(database=selected)
            build_desktop_application(database=selected)
        self.assertEqual(2, init.call_count)
        self.assertEqual([((selected,), {}), ((selected,), {})], connections.call_args_list)

    def test_each_builder_forwards_one_exact_initialization_clock_sample(self):
        selected = Path("selected.sqlite3")
        initialization_now = datetime(2027, 1, 1, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv"))
        for builder in (build_desktop_workflow, build_desktop_application):
            with self.subTest(builder=builder.__name__):
                clock = Mock(return_value=initialization_now)
                with patch("application.composition.SQLiteHouseholds.initialize"), patch("application.composition.SQLiteHouseholds.workspace_context", return_value=HouseholdContext("legacy", None, 0)), patch("application.composition.SQLiteMetering.initialize"), patch("db.init_db") as init, patch("db.connection_factory", return_value=object()):
                    builder(database=selected, clock=clock)
                self.assertEqual([call(selected, now=initialization_now)], init.call_args_list)
                self.assertEqual(1, clock.call_count)

    def test_real_database_initialization_uses_the_supplied_calendar_month(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            build_desktop_workflow(
                database=database,
                clock=lambda: datetime(2026, 7, 22, 12, 0),
            )
            with db.get_connection(database) as connection:
                rates = connection.execute("""
                    SELECT tc.service_key, tc.key, tr.effective_from
                    FROM tariff_rates tr
                    JOIN tariff_components tc ON tc.id = tr.component_id
                    ORDER BY tc.service_key, tc.key
                """).fetchall()
        self.assertEqual(8, len(rates))
        self.assertEqual(
            {
                ("electricity", "day"), ("electricity", "night"),
                ("gas", "usage"), ("gas_dist", "distribution"),
                ("water", "supply"), ("water", "drainage"),
                ("water", "subscription"), ("garbage", "monthly"),
            },
            {(rate["service_key"], rate["key"]) for rate in rates},
        )
        self.assertEqual({"2026-06-01"}, {rate["effective_from"] for rate in rates})

    def test_workflow_keeps_using_a_mutable_clock_after_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            moments = Mock(side_effect=[
                datetime(2026, 7, 22, 12, 0), datetime(2026, 8, 2, 12, 0),
            ])
            workflow = build_desktop_workflow(
                database=database, clock=moments,
            )
            self.assertEqual("2026-07", workflow.period_form().period)
            self.assertEqual(2, moments.call_count)

    def test_application_workflow_keeps_using_the_original_clock_after_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            clock = Mock(side_effect=[
                datetime(2026, 7, 22, 12, 0), datetime(2026, 8, 2, 12, 0),
            ])
            application = build_desktop_application(database=database, clock=clock)
            self.assertEqual("2026-07", application.workflows.period_form().period)
            self.assertEqual(2, clock.call_count)

    def test_kyiv_january_initialization_seeds_the_previous_december(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            build_desktop_workflow(
                database=database,
                clock=lambda: datetime(2027, 1, 1, 0, 5, tzinfo=ZoneInfo("Europe/Kyiv")),
            )
            with db.get_connection(database) as connection:
                periods = {row[0] for row in connection.execute(
                    "SELECT effective_from FROM tariff_rates"
                )}
        self.assertEqual({"2026-12-01"}, periods)

    def test_authoritative_database_keeps_its_initial_tariff_period(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "desktop.sqlite3"
            build_desktop_workflow(
                database=database,
                clock=lambda: datetime(2026, 7, 22, 12, 0),
            )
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
            'import application.metering_storage; import adapters.sqlite_metering',
        ):
            with self.subTest(script=script):
                self.run_script(script)

    def test_lazy_exports_preserve_identity_and_public_population(self):
        self.run_script('''
import sys
import application
import application.metering_storage
import application.desktop_metering_contract
import application.desktop_metering_workflow
assert 'application.composition' not in sys.modules
expected = {'ActionKey', 'ActionTone', 'DesktopApplication', 'DesktopWorkflow',
'DesktopBillingWorkflows', 'DesktopPeriodWorkflows', 'DesktopReadWorkflows',
'DesktopSettingsWorkflows', 'DesktopWorkflows', 'DesktopWorkflowError',
'RefreshTarget', 'RecalculationRequest', 'ReminderTone', 'RowRole', 'StatusTone',
'ValidationError', 'build_desktop_application', 'build_desktop_workflow',
'CompleteInitialConfiguration', 'OnboardingError', 'OnboardingState', 'OnboardingWorkflow'}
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
