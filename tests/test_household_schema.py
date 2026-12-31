"""Synthetic structural falsifiers for empty additive household storage."""
import sqlite3
import unittest

import db_households
import db_metering
import db_utility_configuration
from core.households import HouseholdError
from db_migrations import _create_schema


class HouseholdSchemaTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.execute("CREATE TABLE readings(period TEXT PRIMARY KEY)")
        self.conn.execute("CREATE TABLE tariffs(key TEXT PRIMARY KEY)")
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        self.conn.execute("INSERT INTO utility_services(key,title,billing_mode,sort_order) VALUES ('legacy','Legacy','calculated',0)")
        self.conn.execute("INSERT INTO periods VALUES ('2025-01')")
        self.conn.execute("INSERT INTO charges(period,service_key,calculated,billed,status) VALUES ('2025-01','legacy','50','60',0)")
        self.conn.execute("INSERT INTO account_payments(account_key,period,amount) VALUES ('legacy','2025-01','10')")
        self.conn.execute("INSERT INTO readings VALUES ('2025-01')")
        self.conn.commit()
        self.before = tuple(self.conn.iterdump())
        db_households.initialize(self.conn)

    def test_v2_nullable_relationships_and_reopen_preserve_rows(self):
        c = self.conn
        self.assertEqual(c.execute('SELECT version FROM household_schema_versions').fetchall(), [(2,)])
        self.assertEqual(c.execute('SELECT version FROM utility_configuration_schema_versions').fetchall(), [(2,)])
        c.execute("INSERT INTO metering_households VALUES ('h','Home',NULL)")
        c.execute("INSERT INTO household_accounts(account_id,household_id,title) VALUES ('a','h','Account')")
        c.execute("INSERT INTO household_services(service_id,household_id,title) VALUES ('s','h','Service')")
        c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,billing_method) VALUES ('h','s','2026-01','a','monthly_amount')")
        c.execute("INSERT INTO household_periods(household_id,month) VALUES ('h','2026-01')")
        c.execute("INSERT INTO household_write_scope VALUES ('h','2026-01','s','period_save')")
        c.execute("INSERT INTO household_charges(household_id,month,service_id,account_id,assignment_month,title,billing_method,billed,obligation_basis) VALUES ('h','2026-01','s','a','2026-01','Service','monthly_amount','0','billed')")
        c.execute('DELETE FROM household_write_scope')
        c.commit()
        before = tuple(c.iterdump())
        db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), before)
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_assignment_method_distinguishes_legacy_and_explicit_boundaries(self):
        c = self.conn
        c.execute("INSERT INTO metering_households VALUES ('h','Home',NULL)")
        c.execute("INSERT INTO household_accounts(account_id,household_id,title) VALUES ('a','h','Account')")
        c.execute("INSERT INTO household_services(service_id,household_id,title) VALUES ('s','h','Service')")
        c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id) VALUES ('h','s','2025-01','a')")
        c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,billing_method) VALUES ('h','s','2026-01','a','monthly_amount')")
        self.assertEqual(c.execute('SELECT billing_method FROM household_assignments ORDER BY effective_month').fetchall(), [(None,), ('monthly_amount',)])
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,billing_method) VALUES ('h','s','2027-01','a','invalid')")
        c.commit()
        before = tuple(c.iterdump())
        db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), before)

    def test_catalogue_register_upgrade_rolls_back_and_preserves_endpoints(self):
        c = self.conn
        c.executescript("""
            DROP TABLE utility_catalogue_meters;
            INSERT INTO metering_households VALUES ('h','Home',NULL);
            INSERT INTO utility_catalog_services(catalog_service_id,title) VALUES ('opaque','Service');
            INSERT INTO household_services(service_id,household_id,catalog_service_id,title)
                VALUES ('s','h','opaque','Service');
            INSERT INTO utility_agreements(service_id,household_id,origin) VALUES ('s','h','legacy');
            INSERT INTO metering_streams(stream_id,household_id) VALUES ('linked','h'),('unbound','h');
            INSERT INTO metering_channels VALUES ('linked','A','night','u',0),('linked','B','bad','u',1),
                ('unbound','C','main','other',0);
            INSERT INTO metering_episodes VALUES ('episode','linked','2026-01',0,NULL,NULL);
            INSERT INTO metering_episode_values VALUES ('episode','linked','opening','2026-01','A','17');
            INSERT INTO utility_measurement_bindings VALUES ('h','s','x','2026-01','night','single','legacy'),
                ('h','s','x','2026-02','night','single','explicit');
            INSERT INTO utility_source_terms VALUES ('s','x','2026-01','linked','A'),
                ('s','x','2026-02','linked','A');
        """)
        before = tuple(c.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'upgrade shape'):
            db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), before)

        c.execute("UPDATE metering_channels SET role='day' WHERE channel_id='B'")
        c.commit()
        sources = c.execute('SELECT * FROM utility_source_terms').fetchall()
        readings = c.execute('SELECT * FROM metering_episode_values').fetchall()
        db_households.initialize(c)
        self.assertEqual(c.execute('SELECT * FROM utility_catalogue_meters').fetchall(), [('linked', 'opaque')])
        self.assertEqual(c.execute('SELECT channel_id,role,unit FROM metering_channels ORDER BY channel_id').fetchall(),
                         [('A','1','u'), ('B','2','u'), ('C','main','other')])
        self.assertEqual(c.execute('SELECT role_key FROM utility_measurement_bindings').fetchall(),
                         [('meter:1',), ('meter:1',)])
        self.assertEqual(c.execute('SELECT * FROM utility_source_terms').fetchall(), sources)
        self.assertEqual(c.execute('SELECT * FROM metering_episode_values').fetchall(), readings)
        upgraded = tuple(c.iterdump())
        db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), upgraded)

    def test_v1_schema_requires_regeneration_without_mutation(self):
        c = self.conn
        c.execute('DROP TABLE household_schema_versions')
        c.execute('CREATE TABLE household_schema_versions (version INTEGER PRIMARY KEY CHECK(version=1))')
        c.execute('INSERT INTO household_schema_versions VALUES (1)')
        c.commit()
        before = tuple(c.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'regeneration required'):
            db_households.initialize(c)
        self.assertEqual(tuple(c.iterdump()), before)

    def fixture(self):
        c = self.conn
        c.executemany('INSERT INTO metering_households VALUES (?, ?, NULL)', [('a', 'Same'), ('b', 'Same')])
        c.execute("INSERT INTO metering_suppliers VALUES ('supplier','Supplier')")
        c.executemany('INSERT INTO metering_supplier_accounts VALUES (?, ?, ?, ?)', [('sa','a','supplier','123'), ('sb','b','supplier','123')])
        c.executemany('INSERT INTO household_accounts(account_id,household_id,supplier_account_id,title) VALUES (?,?,?,?)', [('aa','a','sa','Account'),('ab','b','sb','Account')])
        c.execute("INSERT INTO household_plans(plan_id,name,structure_signature) VALUES ('plan','Shared','water:1')")
        c.executemany('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title) VALUES (?,?,?,?,?)', [('cold','a','water',1,'Cold'),('hot','a','water',1,'Hot'),('other','b','water',1,'Cold')])
        c.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) VALUES ('a','cold','2026-06','aa','plan')")
        c.execute("INSERT INTO household_periods(household_id,month) VALUES ('a','2026-06')")
        c.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','cold','period_save')")
        c.execute("INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,assignment_month,preset_key,preset_version,title,calculated,obligation_basis) VALUES ('a','2026-06','cold','aa','plan','2026-06','water',1,'Cold','10','calculated')")
        c.execute("DELETE FROM household_write_scope")
        c.commit()

    def test_restart_is_empty_idempotent_and_preserves_legacy(self):
        db_households.initialize(self.conn)
        for (name,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'household_%' AND name NOT IN ('household_schema_versions','household_reporting_default')"):
            self.assertEqual(self.conn.execute(f'SELECT count(*) FROM {name}').fetchone()[0], 0, name)
        self.assertEqual(self.conn.execute(
            'SELECT days,revision FROM household_reporting_default WHERE singleton=1',
        ).fetchall(), [(0, 0)])
        after = tuple(line for line in self.conn.iterdump() if 'household_' not in line and not any('\"' + name + '\"' in line for name in db_utility_configuration.TABLES) and not line.startswith(('CREATE TRIGGER household_', 'CREATE INDEX household_')))
        # Independently compare every original table's row payload, including legacy money.
        self.assertEqual([line for line in self.before if line.startswith('INSERT INTO')], [line for line in after if line.startswith('INSERT INTO')])
        self.assertEqual(self.conn.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_duplicate_presets_and_foreign_owner_rejection(self):
        self.fixture()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM household_services WHERE household_id='a' AND preset_key='water'").fetchone()[0], 2)
        for sql in (
            "UPDATE household_accounts SET supplier_account_id='sb' WHERE account_id='aa'",
            "INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) VALUES ('a','hot','2026-07','ab','plan')",
            "UPDATE household_assignments SET submission_supplier_account_id='sb'",
            "INSERT INTO household_payment_reversals(fact_id,household_id,account_id,reason) VALUES ('foreign','a','aa','test')",
        ):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                self.conn.execute(sql)

    def test_invalid_months_and_immutable_history(self):
        self.fixture()
        for month in ('0000-01', '2026-00', '2026-13', '2026-1', 'xxxx-01'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', ('b', month))
        self.conn.execute("INSERT INTO household_payments(fact_id,household_id,account_id,effective_month,amount) VALUES ('p','a','aa','2026-06','10')")
        self.conn.execute("INSERT INTO household_payment_reversals(fact_id,household_id,account_id,reason) VALUES ('p','a','aa','Mistake')")
        for sql in ("UPDATE household_payments SET amount='20'", "DELETE FROM household_payments", "DELETE FROM household_payment_reversals", "UPDATE household_charges SET title='New'", "DELETE FROM household_charges"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(sql)
        self.assertEqual(self.conn.execute('SELECT amount FROM household_payments').fetchall(), [('10',)])

    def test_displaced_accounts_upgrade_and_enforce_same_household_ownership(self):
        self.fixture()
        self.conn.execute('DROP TABLE household_displaced_accounts')
        self.conn.commit()
        prior_assignments = tuple(self.conn.execute('SELECT * FROM household_assignments'))
        db_households.initialize(self.conn)
        self.assertEqual((), tuple(self.conn.execute('SELECT * FROM household_displaced_accounts')))
        self.assertEqual(prior_assignments, tuple(self.conn.execute('SELECT * FROM household_assignments')))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO household_displaced_accounts VALUES ('a','cold','foreign')")
        self.conn.execute("INSERT INTO household_displaced_accounts VALUES ('a','cold','aa')")
        self.conn.commit()
        db_households.initialize(self.conn)
        self.assertEqual((('a', 'cold', 'aa'),), tuple(self.conn.execute('SELECT * FROM household_displaced_accounts')))

    def test_atomic_failure_and_partial_schema_rejected(self):
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        with self.assertRaises(HouseholdError):
            db_households.initialize(c)
        self.assertEqual(c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'household_%'").fetchall(), [])
        self.conn.execute('DROP TABLE household_workspace_state')
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        with self.assertRaises(HouseholdError):
            db_households.initialize(self.conn)
        self.assertEqual(tuple(self.conn.iterdump()), before)

    def scoped_snapshots(self):
        self.fixture()
        self.conn.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','cold','period_save')")
        self.conn.execute("INSERT INTO household_charge_lines VALUES ('a','2026-06','cold',0,'supply','Water','metered','m3','2','5','10',NULL,NULL)")
        self.conn.execute("INSERT INTO household_charge_inputs VALUES ('a','2026-06','cold','quantity','2')")
        self.conn.execute("INSERT INTO household_charge_provenance VALUES ('a','2026-06','cold',1,'original')")
        self.conn.execute('DELETE FROM household_write_scope')
        self.conn.commit()

    def test_exact_scope_and_guard_matrix(self):
        self.scoped_snapshots()
        mutations = (
            "UPDATE household_charges SET calculated='20'",
            "INSERT INTO household_charge_lines VALUES ('a','2026-06','cold',1,'x','X','fixed','','1','1','1',NULL,NULL)",
            "UPDATE household_charge_lines SET amount='20'",
            "DELETE FROM household_charge_lines",
            "INSERT INTO household_charge_inputs VALUES ('a','2026-06','cold','x','3')",
            "UPDATE household_charge_inputs SET value='3'",
            "DELETE FROM household_charge_inputs",
            "UPDATE household_charge_provenance SET payload='corrected'",
            "DELETE FROM household_charge_provenance",
        )
        for scope in (None, ('a','2026-06','hot','correction'), ('a','2026-06','cold','period_save')):
            if scope:
                self.conn.execute('INSERT INTO household_write_scope VALUES (?,?,?,?)', scope)
            for sql in mutations:
                # period_save permits only first INSERT, never replacing existing saved facts.
                if scope and scope[-1] == 'period_save' and sql.startswith('INSERT'):
                    continue
                with self.assertRaises(sqlite3.IntegrityError, msg=f'{scope}: {sql}'):
                    self.conn.execute(sql)
            self.conn.execute('DELETE FROM household_write_scope')
        self.conn.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','cold','correction')")
        self.conn.execute("UPDATE household_charges SET calculated='20'")
        self.conn.execute("UPDATE household_charge_lines SET amount='20'")
        self.conn.execute("DELETE FROM household_charge_lines")
        self.conn.execute("INSERT INTO household_charge_lines VALUES ('a','2026-06','cold',0,'supply','Water','metered','m3','2','10','20',NULL,NULL)")
        self.conn.execute("UPDATE household_charge_provenance SET payload='corrected'")
        for sql in ("UPDATE household_charge_inputs SET value='3'", "DELETE FROM household_charge_inputs", "UPDATE household_charges SET account_id='ab'", "UPDATE household_charge_lines SET service_id='hot'", "UPDATE household_charge_provenance SET service_id='hot'", "DELETE FROM household_charge_provenance"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(sql)
        self.conn.rollback()
        self.assertEqual(self.conn.execute('SELECT calculated FROM household_charges').fetchall(), [('10',)])
        self.assertEqual(self.conn.execute('SELECT payload FROM household_charge_provenance').fetchall(), [('original',)])
        self.assertEqual(self.conn.execute('SELECT * FROM household_write_scope').fetchall(), [])

    def test_insert_requires_exact_purpose_and_persisted_scope_rejected(self):
        self.fixture()
        self.conn.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) VALUES ('a','hot','2026-06','aa','plan')")
        sql = "INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,assignment_month,preset_key,preset_version,title,obligation_basis) VALUES ('a','2026-06','hot','aa','plan','2026-06','water',1,'Hot','calculated')"
        for purpose in (None, 'correction'):
            if purpose:
                self.conn.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','hot',?)", (purpose,))
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(sql)
            self.conn.execute('DELETE FROM household_write_scope')
        self.conn.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','hot','period_save')")
        self.conn.execute(sql)
        self.conn.execute("INSERT INTO household_charge_provenance VALUES ('a','2026-06','hot',1,'saved')")
        self.conn.execute('DELETE FROM household_write_scope')
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO household_charge_provenance VALUES ('a','2026-06','cold',1,'unscoped')")
        self.conn.execute("INSERT INTO household_write_scope VALUES ('a','2026-06','hot','period_save')")
        self.conn.commit()
        with self.assertRaises(HouseholdError):
            db_households.initialize(self.conn)
        self.assertEqual(self.conn.execute('SELECT purpose FROM household_write_scope').fetchall(), [('period_save',)])

    def test_ddl_failure_rolls_back_entire_initializer(self):
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.execute('CREATE TABLE readings(period TEXT)')
        c.execute('CREATE TABLE tariffs(key TEXT)')
        _create_schema(c)
        c.commit()
        db_metering.initialize(c)
        before = tuple(c.iterdump())
        c.set_authorizer(lambda action, _a, _b, _db, _trigger: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_INDEX else sqlite3.SQLITE_OK)
        with self.assertRaises(sqlite3.DatabaseError):
            db_households.initialize(c)
        c.set_authorizer(None)
        self.assertEqual(tuple(c.iterdump()), before)
        c.row_factory = sqlite3.Row
        db_households.initialize(c)
        db_households.initialize(c)
