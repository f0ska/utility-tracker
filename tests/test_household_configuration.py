"""Behavioral configuration tests use only synthetic isolated databases."""
import sqlite3
import unittest
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal

import db_households
import db_metering
from adapters.sqlite_households import SQLiteHouseholds
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from core.catalog import TariffRateDefinition
from core.households import (
    HouseholdComponentBinding,
    HouseholdConflictError,
    HouseholdError,
)
from db_migrations import _create_schema


class HouseholdConfigurationTests(unittest.TestCase):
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
        self.store = SQLiteHouseholds(connection)
        self.a = self.store.create_household('A').household_id
        self.b = self.store.create_household('B').household_id
        self.supplier = self.store.create_supplier('Shared').supplier_id
        self.sa = self.store.create_supplier_account(self.a, self.supplier, '123')
        self.sb = self.store.create_supplier_account(self.b, self.supplier, '123')
        self.aa = self.store.create_account(self.a, 'A', self.sa.supplier_account_id)
        self.ab = self.store.create_account(self.b, 'B', self.sb.supplier_account_id)
        self.plan = self.store.create_plan('water', 'Shared water', self.supplier, {'supply': (TariffRateDefinition('2026-01-01', Decimal('10')), )})
        for stream, household in [('a-stream', self.a), ('b-stream', self.b), ('a-other', self.a)]:
            self.conn.execute('INSERT INTO metering_streams VALUES (?,?,0)', (stream, household))
            self.conn.execute("INSERT INTO metering_channels VALUES (?,'main','main','м³',0)", (stream,))
        self.conn.commit()
        self.cold = self.service('Cold')
        self.hot = self.service('Hot')

    def service(self, title, **kwargs):
        return self.store.create_service(self.a, 'water', title, '2026-01', self.aa.account_id, self.plan.plan_id, bindings=(('supply', 'a-stream', 'main'), ('drainage', 'a-stream', 'main')), **kwargs)

    def save_charge(self, month):
        c = self.conn
        c.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', (self.a, month))
        c.execute("INSERT INTO household_write_scope VALUES (?,?,?,'period_save')", (self.a, month, self.cold.service_id))
        c.execute("INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,assignment_month,preset_key,preset_version,title,calculated,obligation_basis) VALUES (?,?,?,?,?,'2026-01','water',1,'Cold','10','calculated')", (self.a, month, self.cold.service_id, self.aa.account_id, self.plan.plan_id))
        c.execute('DELETE FROM household_write_scope')
        c.commit()

    def test_repeat_instances_and_account_identity(self):
        self.assertNotEqual(self.aa.account_id, self.ab.account_id)
        self.assertNotEqual(self.sa.supplier_account_id, self.sb.supplier_account_id)
        self.assertEqual(self.store.create_account(self.a, 'Reuse', self.sa.supplier_account_id), self.aa)
        self.assertEqual(len(self.store.list_services(self.a)), 2)
        self.assertNotEqual(self.cold.service_id, self.hot.service_id)
        resolved = self.store.resolve_service(self.a, self.hot.service_id, '2026-02')
        self.assertEqual(resolved.assignment.account_id, self.aa.account_id)
        self.assertIsNone(resolved.assignment.submission_supplier_account_id)
        self.assertEqual({b.stream_id for b in resolved.bindings}, {'a-stream'})

    def test_copy_plan_has_independent_identity_and_same_rates(self):
        copied = self.store.copy_plan(self.plan.plan_id, 'Copy', 0)
        self.assertNotEqual(copied.plan_id, self.plan.plan_id)
        self.assertEqual(copied.components, self.store.get_plan(self.plan.plan_id).components)
        with self.assertRaises(HouseholdConflictError):
            self.store.copy_plan(self.plan.plan_id, 'Stale', 1)
        self.assertEqual(len(self.store.list_plans()), 2)

    def test_assignment_history_revision_and_old_accounts(self):
        new = self.store.create_account(self.a, 'Unknown supplier')
        changed = self.store.assign_service(self.a, self.cold.service_id, '2026-03', new.account_id, self.plan.plan_id, expected_revision=0, submission_supplier_account_id=self.sa.supplier_account_id)
        self.assertEqual(changed.revision, 1)
        self.assertEqual(self.store.resolve_service(self.a, self.cold.service_id, '2026-02').assignment.account_id, self.aa.account_id)
        self.assertEqual(self.store.resolve_service(self.a, self.cold.service_id, '2026-03').assignment.account_id, new.account_id)
        self.assertEqual(len(self.store.list_accounts(self.a)), 2)
        with self.assertRaises(HouseholdConflictError):
            self.store.assign_service(self.a, self.cold.service_id, '2026-04', self.aa.account_id, self.plan.plan_id, expected_revision=0)

    def test_foreign_roles_and_incompatible_plan_rollback(self):
        incompatible = self.store.create_plan('garbage', 'Garbage')
        other_supplier = self.store.create_supplier('Other')
        wrong_supplier_plan = self.store.create_plan('water', 'Wrong supplier', other_supplier.supplier_id)
        for account, plan, submission in [(self.ab.account_id, self.plan.plan_id, None), (self.aa.account_id, incompatible.plan_id, None), (self.aa.account_id, self.plan.plan_id, self.sb.supplier_account_id), (self.aa.account_id, wrong_supplier_plan.plan_id, None)]:
            with self.assertRaises(HouseholdError):
                self.store.assign_service(self.a, self.cold.service_id, '2026-02', account, plan, expected_revision=0, submission_supplier_account_id=submission)
        self.assertEqual(len(self.store.histories(self.a, self.cold.service_id)[0]), 1)
        self.assertEqual(self.store.list_services(self.a)[0].revision, 0)

    def test_activity_final_month_and_retained_assignment(self):
        self.store.disconnect_service(self.a, self.cold.service_id, '2026-02', expected_revision=0)
        self.assertTrue(self.store.resolve_service(self.a, self.cold.service_id, '2026-02').activity.active)
        self.assertFalse(self.store.resolve_service(self.a, self.cold.service_id, '2026-03').activity.active)
        self.store.set_activity(self.a, self.cold.service_id, '2026-06', True, expected_revision=1)
        resumed = self.store.resolve_service(self.a, self.cold.service_id, '2026-06')
        self.assertTrue(resumed.activity.active)
        self.assertEqual(resumed.assignment.plan_id, self.plan.plan_id)
        self.assertEqual(resumed.service.revision, 2)

    def test_saved_interval_protection_and_next_event(self):
        new = self.store.create_account(self.a, 'New')
        self.save_charge('2026-04')
        before = tuple(self.conn.iterdump())
        for action in [lambda: self.store.assign_service(self.a, self.cold.service_id, '2026-02', new.account_id, self.plan.plan_id, expected_revision=0), lambda: self.store.set_activity(self.a, self.cold.service_id, '2026-02', False, expected_revision=0)]:
            with self.assertRaises(HouseholdError):
                action()
            self.assertEqual(tuple(self.conn.iterdump()), before)
        # A same-resolution redundant assignment may remain a no-op.
        self.assertEqual(self.store.assign_service(self.a, self.cold.service_id, '2026-02', self.aa.account_id, self.plan.plan_id, expected_revision=0).revision, 0)
        self.store.assign_service(self.a, self.cold.service_id, '2026-05', new.account_id, self.plan.plan_id, expected_revision=0)
        self.assertEqual(len(self.store.histories(self.a, self.cold.service_id)[0]), 2)

    def test_backdated_change_stops_at_next_event(self):
        new = self.store.create_account(self.a, 'New')
        self.store.assign_service(self.a, self.cold.service_id, '2026-04', new.account_id, self.plan.plan_id, expected_revision=0)
        self.save_charge('2026-05')
        # April supersedes this backdated edit before the saved month.
        self.store.assign_service(self.a, self.cold.service_id, '2026-02', new.account_id, self.plan.plan_id, expected_revision=1)
        self.assertEqual(self.store.resolve_service(self.a, self.cold.service_id, '2026-03').assignment.account_id, new.account_id)

    def test_binding_validation_and_saved_pin(self):
        def bindings(stream):
            return tuple(HouseholdComponentBinding(self.a, self.cold.service_id, key, stream, 'main') for key in ('supply', 'drainage'))
        with self.assertRaises(HouseholdError):
            self.store.replace_bindings(self.a, self.cold.service_id, bindings('b-stream'), expected_revision=0)
        with self.assertRaises(HouseholdError):
            self.store.replace_bindings(self.a, self.cold.service_id, bindings('a-stream')[:1], expected_revision=0)
        self.save_charge('2026-02')
        with self.assertRaises(HouseholdError):
            self.store.replace_bindings(self.a, self.cold.service_id, bindings('a-other'), expected_revision=0)
        self.assertEqual({b.stream_id for b in self.store.resolve_service(self.a, self.cold.service_id, '2026-02').bindings}, {'a-stream'})

    def test_binding_replacement_revision_and_legacy_refusal(self):
        bindings = tuple(HouseholdComponentBinding(self.a, self.cold.service_id, key, 'a-other', 'main') for key in ('supply', 'drainage'))
        changed = self.store.replace_bindings(self.a, self.cold.service_id, bindings, expected_revision=0)
        self.assertEqual(changed.revision, 1)
        with self.assertRaises(HouseholdConflictError):
            self.store.replace_bindings(self.a, self.cold.service_id, bindings, expected_revision=0)
        self.conn.execute("INSERT INTO metering_activations VALUES ('a-stream',?,'2026-01','manual')", (self.a,))
        self.conn.commit()
        before = len(self.store.list_services(self.a))
        with self.assertRaises(HouseholdError):
            self.service('Legacy source')
        self.assertEqual(len(self.store.list_services(self.a)), before)

    def test_failed_creation_is_atomic(self):
        before = tuple(self.conn.iterdump())
        with self.assertRaises(HouseholdError):
            self.store.create_service(self.a, 'water', 'Incomplete', '2026-01', self.aa.account_id, self.plan.plan_id)
        self.assertEqual(tuple(self.conn.iterdump()), before)
        with self.assertRaises(HouseholdError):
            self.store.create_account(self.a, 'Foreign', self.sb.supplier_account_id)
        self.assertEqual(tuple(self.conn.iterdump()), before)

    def test_retained_forms_reject_switch_and_stale_revision(self):
        workflow = DesktopHouseholdWorkflow(self.store)
        workflow.select_household(self.a)
        form = workflow.assignment_form(self.cold.service_id, '2026-02')
        workflow.select_household(self.b)
        with self.assertRaises(HouseholdConflictError):
            workflow.submit_assignment(form)
        workflow.select_household(self.a)
        with self.assertRaises(HouseholdConflictError):
            workflow.submit_assignment(form)
        activity = workflow.disconnection_form(self.cold.service_id, '2026-02')
        workflow.submit_activity(activity)
        with self.assertRaises(HouseholdConflictError):
            workflow.submit_activity(replace(activity, active=True))

    def test_invalid_month_foreign_service_and_before_start(self):
        for month in ('2026-13', '0000-01', '2025-12'):
            with self.assertRaises(HouseholdError):
                self.store.resolve_service(self.a, self.cold.service_id, month)
        with self.assertRaises(HouseholdError):
            self.store.resolve_service(self.b, self.cold.service_id, '2026-02')
        self.assertEqual(self.conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM periods').fetchone()[0], 0)
