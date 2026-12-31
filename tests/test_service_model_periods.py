"""Period snapshots for a shared catalogue subscription with monthly amounts."""
import json
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import cast
from unittest.mock import Mock, patch

import db_households
import db_metering
from adapters.household_ledger import HouseholdLedger
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from application.household_storage import HouseholdChargeSnapshot
from core.catalog import ChargeKind
from core.configuration_validation import HouseholdError
from core.households import (
    HouseholdService,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
)
from core.period_workflow import (
    AmountUpdate,
    CalculationDetailsStatus,
    ChargeLineSnapshot,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import PeriodUtility
from db_migrations import _create_schema


class MonthlyAmountTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)
        c = self.conn
        c.execute("INSERT INTO metering_households VALUES ('h','Home',NULL)")
        c.execute("INSERT INTO metering_suppliers VALUES ('p','Provider')")
        c.execute("INSERT INTO metering_supplier_accounts VALUES ('pa','h','p','123')")
        c.execute("INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES ('a','h','Account','pa')")
        c.execute("INSERT INTO utility_catalog_services(catalog_service_id,title) VALUES ('c','Catalogue title')")
        c.execute("INSERT INTO household_services(service_id,household_id,title,catalog_service_id) VALUES ('s','h','Subscription title','c')")
        c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,provider_id,billing_method) VALUES ('h','s','2026-01','a','p','monthly_amount')")
        c.execute("INSERT INTO household_activity(household_id,service_id,effective_month,active) VALUES ('h','s','2026-01',1)")
        c.commit()
        @contextmanager
        def connection():
            yield self.conn
        self.today = date(2026, 2, 15)
        self.store = SQLiteHouseholds(connection, desktop_clock=lambda: self.today)
        self.periods = HouseholdPeriods(self.store)
        self.resolved = ResolvedService(HouseholdService('s','h',None,None,'Subscription title',catalog_service_id='c'), ServiceAssignment('h','s','2026-01','a',None,billing_method='monthly_amount',provider_id='p'), ServiceActivity('h','s','2026-01',True), None, (), ())
        self.patcher = patch.object(self.periods, '_resolved', return_value=(self.resolved,))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_monthly_snapshot_and_no_carry_forward(self):
        editor = self.periods.editor('h','2026-01')
        charge = self.periods.save(editor, (UtilityPeriodInput('s', billed=AmountUpdate(Decimal('0'))),)).charges[0]
        self.assertEqual((charge.billed, charge.calculated, charge.lines, charge.plan_id, charge.catalog_service_id), (Decimal('0'), None, (), None, 'c'))
        payload = json.loads(charge.provenance)
        self.assertEqual((payload['catalog_service_title'], payload['subscription_title'], payload['provider_id'], payload['billing_method']), ('Catalogue title', 'Subscription title', 'p', 'monthly_amount'))
        self.assertEqual(self.conn.execute('SELECT payload_version FROM household_charge_provenance').fetchone()[0], 3)
        details = HouseholdPeriodReader._details(charge)
        self.assertEqual(details.calculation_details, CalculationDetailsStatus.NOT_APPLICABLE)
        self.conn.execute("UPDATE utility_catalog_services SET title='Changed' WHERE catalog_service_id='c'")
        self.conn.commit()
        self.assertEqual(json.loads(self.periods.read('h','2026-01').charges[0].provenance)['catalog_service_title'], 'Catalogue title')
        history_charge = HouseholdLedger(self.store, 'h').history_snapshot().charges[0]
        self.assertEqual((history_charge.catalog_service_id, history_charge.catalog_service_title, history_charge.service_type_id), ('c', 'Catalogue title', None))
        self.today = date(2026, 3, 15)
        editor = self.periods.editor('h','2026-02')
        for missing in (None, AmountUpdate(None)):
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(HouseholdError, 'No eligible readings or charges'):
                    self.periods.save(editor, (UtilityPeriodInput('s', billed=missing),))
                self.assertEqual(self.conn.execute("SELECT count(*) FROM household_periods WHERE month='2026-02'").fetchone()[0], 0)
        charge = self.periods.save(editor, (UtilityPeriodInput('s', billed=AmountUpdate(Decimal('42.50'))),)).charges[0]
        self.assertEqual(charge.billed, Decimal('42.50'))

    def test_invalid_amounts_roll_back_month(self):
        for amount in (Decimal('-1'), Decimal('NaN'), Decimal('Infinity')):
            with self.subTest(amount=amount):
                editor = self.periods.editor('h','2026-01')
                with self.assertRaisesRegex(PeriodCalculationError, 'finite and non-negative'):
                    self.periods.save(editor, (UtilityPeriodInput('s', billed=AmountUpdate(amount)),))
                self.assertEqual(self.conn.execute('SELECT count(*) FROM household_periods').fetchone()[0], 0)

    def test_saved_v2_quantity_projection_remains_readable(self):
        payload = {'assignment': {'submission_supplier_account_id': None}, 'billing_mode': 'metered',
                   'measurement_bindings': [], 'measurement_roles': [], 'bindings': [], 'streams': [],
                   'plan': {'components': [{'key': 'q', 'title': 'Quantity', 'kind': 'quantity', 'unit': 'м³', 'channel_key': None}]}}
        line = ChargeLineSnapshot('q', 'Quantity', ChargeKind.QUANTITY, 'м³', Decimal('2'), Decimal('5'), Decimal('10'))
        charge = HouseholdChargeSnapshot('h', '2025-01', 's', 'a', 'old-plan', 'Old', None, '', '',
                                         Decimal('10'), None, 'calculated', 0, (line,), (('q', Decimal('2')),), json.dumps(payload))
        details = HouseholdPeriodReader._details(charge)
        self.assertEqual((details.calculated, details.lines), (Decimal('10'), (line,)))
        periods = Mock()
        reader = HouseholdPeriodReader(periods, 'h')
        reader.get_period_details = Mock(return_value=Mock(utilities=(details,)))
        periods.read.return_value = Mock(charges=(charge,))
        self.assertEqual(cast(tuple[PeriodUtility, ...], reader.get_utilities('2025-01'))[0].description, 'Обсяг: 2 м³')
