"""New-workspace provisioning through the no-clobber publication boundary."""
import sqlite3
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import db
from adapters.onboarding_sqlite import SQLiteHouseholdInitialConfiguration
from application.composition import build_desktop_workflow
from application.onboarding import (
    CompleteHouseholdConfiguration,
    HouseholdInitialService,
    HouseholdOnboardingWorkflow,
)


class HouseholdOnboardingTests(unittest.TestCase):
    def test_repeatable_instances_manual_baseline_and_no_money(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'new.sqlite'
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, now=datetime(2026, 2, 21)))
            workflow.complete(CompleteHouseholdConfiguration('Home', 'Synthetic', '2026-01', (
                HouseholdInitialService('water', 'Cold', '123', (('supply', '10'), ('drainage', '2'), ('subscription', '3')), (('main', '100'),)),
                HouseholdInitialService('water', 'Hot', '', (('supply', '11'), ('drainage', '2'), ('subscription', '3')), None),
            )))
            desktop = build_desktop_workflow(db.connection_factory(target), clock=lambda: datetime(2026, 2, 21))
            assert desktop.context is not None
            self.assertEqual('household', desktop.context.workspace_kind)
            self.assertEqual({'Cold', 'Hot'}, {s.title for s in desktop.list_services()})
            streams = desktop.list_streams()
            self.assertEqual([0, 1], sorted(len(s.episodes) for s in streams))
            self.assertEqual(Decimal('100'), next(s for s in streams if s.episodes).episodes[0].opening_values[0].value)
            with sqlite3.connect(target) as conn:
                for table in ('tariffs', 'accounts', 'utility_services', 'tariff_rates', 'household_periods', 'household_charges', 'household_payments', 'household_adjustments', 'periods', 'charges', 'account_payments', 'account_balance_adjustments'):
                    self.assertEqual(0, conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], table)

    @staticmethod
    def command():
        return CompleteHouseholdConfiguration('Home', '', '2026-01', (
            HouseholdInitialService('water', 'Water', '', (('supply', '10'), ('drainage', '2'), ('subscription', '3')), None),
        ))

    def test_failure_and_racing_publication_preserve_target_boundary(self):
        from adapters.onboarding_sqlite import OnboardingPersistenceError

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'new.sqlite'
            def fail(connection):
                self.assertEqual(1, connection.execute('SELECT count(*) FROM household_services').fetchone()[0])
                raise RuntimeError('injected configuration failure')
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, after_configuration=fail, now=datetime(2026, 2, 21)))
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(self.command())
            self.assertFalse(target.exists())
            self.assertEqual([], list(Path(directory).iterdir()))
            def competing_link(_source, destination):
                Path(destination).write_bytes(b'competing publisher')
                raise FileExistsError('competing publisher')
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, link=competing_link, now=datetime(2026, 2, 21)))
            with self.assertRaises(OnboardingPersistenceError):
                workflow.complete(self.command())
            self.assertEqual(b'competing publisher', target.read_bytes())
            self.assertEqual([target], list(Path(directory).iterdir()))

    def test_invalid_complete_rates_or_openings_never_create_target(self):
        from dataclasses import replace

        from application.onboarding import OnboardingError

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'new.sqlite'
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target))
            command = self.command()
            for service in (
                replace(command.services[0], rates=(('supply', '10'),)),
                replace(command.services[0], opening_values=()),
                replace(command.services[0], opening_values=(('main', '-1'),)),
                replace(command.services[0], opening_values=(('main', 'NaN'),)),
            ):
                with self.assertRaises(OnboardingError):
                    workflow.complete(replace(command, services=(service,)))
                self.assertFalse(target.exists())
            self.assertEqual([], list(Path(directory).iterdir()))

    def test_gtk_coordinator_new_mode_rebuilds_selected_household_after_publication(self):
        from application.composition import build_desktop_application
        from application.gtk_startup import GtkStartupCoordinator

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'new.sqlite'
            coordinator = GtkStartupCoordinator(target, build_desktop_application, clock=lambda: datetime(2026, 2, 21))
            self.assertIsNone(coordinator.desktop())
            self.assertIn('water', {preset.key for preset in coordinator.state().presets})
            desktop = coordinator.complete(self.command())
            self.assertEqual('household', desktop.workflows.context.workspace_kind)
            self.assertEqual(['Water'], [s.title for s in desktop.workflows.list_services()])
            self.assertFalse(coordinator.needs_onboarding)
