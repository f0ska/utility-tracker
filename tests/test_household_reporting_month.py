"""Calendar behavior across the SQLite household transaction boundary."""
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal

import db_households
import db_metering
from adapters.sqlite_households import SQLiteHouseholds
from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import ServiceSetup
from core.catalog import TariffRateDefinition
from core.households import HouseholdConflictError, HouseholdError
from core.service_catalogue import CatalogService, ProviderCutoff
from db_migrations import _create_schema
from tests.legacy_services import create_preset_service


class HouseholdReportingMonthTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)

        @contextmanager
        def connection():
            yield self.conn

        self.connection = connection
        self.today = date(2026, 12, 1)
        self.store = SQLiteHouseholds(connection, desktop_clock=lambda: self.today)
        self.home = self.store.create_household('Primary home').household_id
        self.empty = self.store.create_household('Empty home').household_id
        self.provider = self.store.create_supplier('Supplier').supplier_id
        self.service = self.monthly_service(self.provider, 'electricity', self.home)

    def account(self, provider, home):
        personal = self.store.create_supplier_account(home, provider, f'account-{provider}')
        return self.store.create_account(home, 'Account', personal.supplier_account_id).account_id

    def monthly_service(self, provider, catalog_id, home, month='2026-01', *, submission_id=None):
        self.store.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService(catalog_id, catalog_id)), (provider,), (),
        )
        command = ServiceSetup(
            home, provider, self.account(provider, home), 'monthly_amount', month, catalog_id,
            submission_supplier_account_id=submission_id,
        )
        return self.store.commit_service(self.store.prepare_service(command)).service_id

    def test_inheritance_zero_kyiv_rollover_and_stale_update(self):
        self.assertEqual(0, self.store.reporting_offset().days)
        self.assertIsNone(self.store.reporting_offset(self.provider).days)
        self.store.save_reporting_offset(-1, 0)
        override = self.store.save_reporting_offset(0, 0, provider_id=self.provider)
        self.today = datetime(2026, 12, 30, 22, tzinfo=UTC)
        self.assertEqual('2026-11', self.store.reporting_month(self.home).month)
        self.assertEqual('2026-12', self.store.reporting_month(self.empty).month)
        inherited = self.store.save_reporting_offset(None, override.revision, provider_id=self.provider)
        self.assertIsNone(inherited.days)
        self.assertEqual('2026-12', self.store.reporting_month(self.home).month)
        with self.assertRaises(HouseholdConflictError):
            self.store.save_reporting_offset(2, override.revision, provider_id=self.provider)
        self.assertEqual(inherited, self.store.reporting_offset(self.provider))
        self.store.delete_household(self.empty)

    def test_offset_reset_before_observation_retains_opening_after_restart(self):
        recipient = self.store.create_supplier('Reading recipient').supplier_id
        submission = self.store.create_supplier_account(self.home, recipient, 'readings')
        service = self.monthly_service(
            self.provider, 'gas', self.home, submission_id=submission.supplier_account_id,
        )
        self.store.save_reporting_offset(-1, 0, provider_id=recipient)
        self.today = date(2026, 12, 31)
        late = self.store.save_reporting_offset(2, 1, provider_id=recipient)
        self.store = SQLiteHouseholds(self.connection, desktop_clock=lambda: self.today)
        retained = self.store.reporting_month(self.home)
        self.assertEqual('2026-12', retained.month)
        self.assertEqual(date(2027, 1, 3), retained.service_dates[service])
        self.assertFalse(retained.service_eligible(service))
        for invalid in (True, 2.5, '2', 10**100):
            with self.subTest(invalid=invalid), self.assertRaises(HouseholdError):
                self.store.save_reporting_offset(invalid, late.revision, provider_id=recipient)  # pyright: ignore[reportArgumentType]
        self.assertEqual(late, self.store.reporting_offset(recipient))
        self.today = date(2027, 1, 3)
        self.assertTrue(self.store.reporting_month(self.home).service_eligible(service))

    def test_submission_company_opens_month_before_service_provider(self):
        recipient = self.store.create_supplier('Reading recipient').supplier_id
        submission = self.store.create_supplier_account(self.home, recipient, 'readings')
        service = self.monthly_service(
            self.provider, 'gas', self.home, submission_id=submission.supplier_account_id,
        )
        self.store.save_reporting_offset(2, 0, provider_id=self.provider)
        early = self.store.save_reporting_offset(-1, 0, provider_id=recipient)

        self.today = date(2026, 12, 31)
        opened = self.store.reporting_month(self.home)
        self.assertEqual('2026-12', opened.month)
        self.assertEqual(date(2026, 12, 31), opened.service_dates[service])
        self.assertTrue(opened.service_eligible(service))
        self.assertEqual(date(2027, 1, 3), opened.service_dates[self.service])
        self.assertFalse(opened.service_eligible(self.service))

        self.store.save_reporting_offset(None, early.revision, provider_id=recipient)
        retained = self.store.reporting_month(self.home)
        self.assertEqual('2026-12', retained.month)
        self.assertEqual(date(2027, 1, 1), retained.service_dates[service])
        self.assertFalse(retained.service_eligible(service))

    def test_cutoff_before_observation_preserves_prior_opening(self):
        other_provider = self.store.create_supplier('Water supplier').supplier_id
        other_service = self.monthly_service(other_provider, 'water', self.home)
        self.store.save_reporting_offset(-1, 0, provider_id=self.provider)
        self.today = date(2026, 12, 31)
        cutoff = ProviderCutoff(self.provider, 'electricity', '2026-12')
        self.store.commit_provider_cutoff(self.store.prepare_provider_cutoff(cutoff))
        retained = self.store.reporting_month(self.home)
        self.assertEqual('2026-12', retained.month)
        self.assertEqual({other_service: date(2027, 1, 1)}, retained.service_dates)
        self.assertFalse(retained.service_eligible(other_service))
        self.assertEqual('2026-11', self.store.reporting_month(self.empty).month)

    def test_offset_rejects_calendar_underflow_when_selecting_a_month(self):
        latest_supported_delay = self.today.toordinal() - date(1, 2, 1).toordinal()
        for provider_id in (None, self.provider):
            current = self.store.reporting_offset(provider_id)
            with self.subTest(provider_id=provider_id):
                with self.assertRaises(HouseholdError):
                    self.store.save_reporting_offset(
                        latest_supported_delay + 1, current.revision, provider_id=provider_id,
                    )
                self.assertEqual(current, self.store.reporting_offset(provider_id))

        self.store.save_reporting_offset(latest_supported_delay, 0)
        home = self.store.create_household('New home').household_id
        self.assertEqual('0001-01', self.store.reporting_month(home).month)

    def test_shared_stream_uses_earliest_active_preset_supplier(self):
        other_provider = self.store.create_supplier('Other supplier').supplier_id
        self.today = date(2026, 12, 5)
        self.conn.execute("INSERT INTO metering_streams VALUES ('water-meter',?,0)", (self.home,))
        self.conn.execute("INSERT INTO metering_channels VALUES ('water-meter','main','main','м³',0)")
        self.conn.commit()
        services = []
        for provider in (self.provider, other_provider):
            plan = self.store.create_plan(
                'water', 'Tariff', provider,
                {'supply': (TariffRateDefinition('2026-01-01', Decimal('10')), )},
            )
            services.append(create_preset_service(
                self.store, self.home, 'water', 'Water', '2026-01', self.account(provider, self.home),
                plan.plan_id, bindings=(('supply', 'water-meter', 'main'), ('drainage', 'water-meter', 'main')),
            ))
        self.store.save_reporting_offset(-2, 0, provider_id=other_provider)
        self.today = date(2026, 12, 30)
        opened = self.store.reporting_month(self.home)
        self.assertEqual('2026-12', opened.month)
        self.assertEqual(date(2026, 12, 30), opened.stream_dates['water-meter'])
        self.assertTrue(opened.stream_eligible('water-meter'))
        self.assertFalse(opened.service_eligible(services[0].service_id))
        self.store.set_activity(self.home, services[1].service_id, '2026-12', False,
                                expected_revision=services[1].revision)
        retained = self.store.reporting_month(self.home)
        self.assertEqual(opened.month, retained.month)
        self.assertEqual(date(2027, 1, 1), retained.stream_dates['water-meter'])
        self.assertFalse(retained.stream_eligible('water-meter'))
