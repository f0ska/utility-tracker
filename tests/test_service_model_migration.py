"""Storage-level checks for the shared catalogue schema and frozen history."""
import sqlite3
import unittest

import db_households
import db_metering
from db_migrations import _create_schema


class ServiceModelSchemaTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)

    def test_shared_catalogue_and_frozen_quantity_history(self):
        c = self.conn
        c.executemany('INSERT INTO metering_households VALUES (?,?,NULL)', [('a', 'A'), ('b', 'B')])
        c.execute("INSERT INTO metering_suppliers VALUES ('p','Provider')")
        c.execute("INSERT INTO utility_catalog_services(catalog_service_id,title) VALUES ('electricity','Electricity')")
        c.execute("INSERT INTO utility_provider_services(provider_id,catalog_service_id) VALUES ('p','electricity')")
        c.execute("INSERT INTO household_plans(plan_id,supplier_id,name,structure_signature) VALUES ('t','p','Tariff','quantity')")
        c.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin) VALUES ('t','p','electricity','explicit')")
        for household in ('a', 'b'):
            c.execute('INSERT INTO household_accounts(account_id,household_id,title) VALUES (?,?,?)', (household, household, household))
            c.execute('INSERT INTO household_services(service_id,household_id,catalog_service_id,title) VALUES (?,?,?,?)', (household, household, 'electricity', 'Power'))
            c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id,provider_id,billing_method) VALUES (?,?,'2025-01',?,'t','p','legacy_quantity')", (household, household, household))
        c.execute("INSERT INTO household_periods(household_id,month) VALUES ('a','2025-01')")
        c.execute("INSERT INTO household_write_scope VALUES ('a','2025-01','a','period_save')")
        c.execute("INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,provider_id,billing_method,catalog_service_id,assignment_month,title,calculated,obligation_basis) VALUES ('a','2025-01','a','a','t','p','legacy_quantity','electricity','2025-01','Power','12','calculated')")
        c.execute("INSERT INTO household_charge_lines VALUES ('a','2025-01','a',0,'area','Area','quantity','m2','3','4','12',NULL,NULL)")
        c.execute('DELETE FROM household_write_scope')
        c.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute("UPDATE household_services SET catalog_service_id=NULL WHERE service_id='a'")
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute("UPDATE household_charges SET catalog_service_id=NULL")
        c.rollback()
        before = tuple(c.iterdump())
        db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), before)
        self.assertEqual(c.execute('SELECT quantity,rate,amount FROM household_charge_lines').fetchall(), [('3', '4', '12')])
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
