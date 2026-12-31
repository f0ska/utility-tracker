"""Full source-universe transfer and independent observable-output checks."""
import json
import sqlite3
import unittest
from dataclasses import replace
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import db
import db_households
import db_metering
from adapters.excel_export import build_periods_workbook
from adapters.household_ledger import HouseholdLedger
from adapters.household_migration import apply, inventory, preview
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.sqlite_account_ledger import read_source_account_ledger
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.resolution import read_quantity_defaults
from core.household_migration import (
    SOURCE_FAMILIES,
    MigrationError,
    parse_manifest,
)
from core.households import HouseholdError
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.period_workflow import UtilityPeriodInput
from presentation.quick_report import build_quick_report
from tests import test_normalized_periods
from tests.legacy_services import create_preset_service
from tests.metering_store import MeterStore
from tests.test_household_periods import reporting_day
from tests.test_normalized_periods import SourcePeriodFixtureReader


class MigrationFixture(unittest.TestCase):
    def setUp(self):
        self.original = test_normalized_periods.NormalizedPeriodReaderTests()
        self.original.setUp()
        self.addCleanup(self.original.tearDown)
        self.path = db.DB_PATH
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.conn.close)
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)
        self.factory = db.connection_factory(self.path)
        self.store = SQLiteHouseholds(self.factory)
        self.populate()
        self.raw = self.mapping()

    def populate(self):
        conn = self.conn
        # Separate financial account without any service, future-effective facts,
        # an empty period and an input-only period are all mandatory populations.
        conn.executemany('INSERT INTO periods VALUES (?)', [('2026-05',),('2026-07',),('2026-08',),('2026-12',)])
        conn.execute("INSERT INTO accounts(service_name,account_number) VALUES ('unused-account','unused')")
        conn.execute("INSERT INTO account_payments(id,account_key,period,amount,paid_date) VALUES (100,'unused-account','2026-08','17.00','2026-08-03')")
        conn.execute("INSERT INTO account_payments(id,account_key,period,amount,paid_date,source_service_key) VALUES (101,'gas','2026-06','2.50','2026-06-21','gas')")
        conn.execute("INSERT INTO account_payment_reversals VALUES (101,'reverse','2026-06-22 01:02:03')")
        conn.execute("INSERT INTO account_balance_adjustments VALUES (100,'gas','2026-12','-3.10','credit','2026-06-01 01:02:03')")
        conn.execute("INSERT INTO account_balance_adjustments VALUES (101,'gas','2026-06','5.50','debit','2026-06-01 04:05:06')")
        conn.execute("INSERT INTO account_balance_adjustment_reversals VALUES (101,'undo','2026-06-03 04:05:06')")
        conn.execute("INSERT INTO charge_skips VALUES (100,'2026-06','gas')")
        conn.execute("INSERT INTO charge_skip_reversals VALUES (100,'undo','2026-06-04 04:05:06')")
        conn.execute("INSERT INTO charge_skips VALUES (101,'2026-06','gas')")
        conn.execute("INSERT INTO utility_services(key,title,billing_mode,catalog_mode,account_key,reading_account_key,sort_order,active) VALUES ('unused','Unused','billed_only','fixed','garbage','garbage',99,0)")
        conn.execute("INSERT INTO tariff_components(id,service_key,key,title,charge_kind,unit,sort_order) VALUES (900,'unused','monthly','Unused','fixed','',0)")
        conn.execute("INSERT INTO tariff_rates VALUES (900,'2025-01-01','4.00')")
        conn.execute("INSERT INTO tariff_components(id,service_key,key,title,charge_kind,unit,sort_order,active) VALUES (901,'gas','retired','Retired','quantity','',99,0)")
        conn.execute("INSERT INTO tariff_rates VALUES (901,'2024-01-01','1.20')")
        conn.execute("INSERT INTO quantity_defaults VALUES (901,'9.00')")
        conn.execute("INSERT INTO charge_quantities VALUES ('2026-07',901,'8.00')")
        conn.execute("INSERT INTO meter_channels(id,service_key,key,title,unit,sort_order,active) VALUES (900,'gas','unused','Unused','м³',99,0)")
        conn.execute("INSERT INTO meter_readings VALUES ('2026-07',900,'4.00')")
        for component in conn.execute('SELECT * FROM tariff_components WHERE active=1 AND service_key<>\'unused\'').fetchall():
            quantity = '20' if component['charge_kind']=='metered' else '1'
            if component['service_key']=='electricity' and component['key']=='night':
                quantity = '10'
            conn.execute('INSERT INTO charge_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', ('2026-06',component['service_key'],component['sort_order'],component['key'],component['title'],component['charge_kind'],component['unit'],quantity,'2.00','40.00',None,None))
        for charge in conn.execute('SELECT period,service_key FROM charges').fetchall():
            conn.execute("INSERT INTO metering_charge_provenance VALUES (?,?,'legacy',1,'{}')",tuple(charge))
        conn.commit()
        # A real activated stream with two physical episodes must be reused intact.
        household = self.store.create_household('Imported home').household_id
        self.household = household
        supplier = self.store.create_supplier('Supplier').supplier_id
        self.supplier_account = self.store.create_supplier_account(household,supplier,'submission').supplier_account_id
        meter = MeterStore(self.factory)
        meter.create_stream(MeasurementStream('real-gas',household,(MeasurementChannel('main','main','м³'),)))
        meter.install('real-gas','old','2026-05',(ChannelValue('main',Decimal(100)),),expected_revision=0)
        meter.remove('real-gas','old','2026-06',(ChannelValue('main',Decimal(102)),),expected_revision=1)
        meter.install('real-gas','new','2026-06',(ChannelValue('main',Decimal(0)),),expected_revision=2)
        meter.save_monthly_reading('real-gas','new',MonthlyReading('2026-06',(ChannelValue('main',Decimal('3.5')),)),expected_revision=3)
        conn.execute("INSERT INTO metering_service_bindings VALUES (?,'gas',?,?)",(household,self.supplier_account,self.supplier_account))
        gas_component = conn.execute("SELECT id FROM tariff_components WHERE service_key='gas' AND key='usage'").fetchone()[0]
        gas_channel = conn.execute("SELECT id FROM meter_channels WHERE service_key='gas' AND key='main'").fetchone()[0]
        conn.execute("INSERT INTO metering_component_bindings VALUES (?,'gas',?,'real-gas','main')",(household,gas_component))
        conn.execute("INSERT INTO metering_activations VALUES ('real-gas',?,'2026-06','manual')",(household,))
        conn.execute("INSERT INTO metering_legacy_channels VALUES (?,'gas','real-gas','main')",(gas_channel,))
        conn.execute("INSERT INTO metering_active_services VALUES ('gas',?,'real-gas')",(household,))
        conn.commit()

    def mapping(self) -> dict[str, Any]:
        source = inventory(self.conn)
        accounts = sorted({s.account_key for s in source.services} | set(source.financial_account_keys))
        households = [dict(household_id=self.household,name='Imported home',address=None),dict(household_id='empty',name='Empty home',address='')]
        services = []
        streams = []
        for service in source.services:
            preset = 'garbage' if service.service_key == 'unused' else service.service_key
            services.append(dict(source_service_key=service.service_key,household_id=self.household,service_id='service-'+service.service_key,preset_key=preset,plan_id='plan-'+service.service_key,title='Future '+service.service_key,cutover_active=service.service_key!='unused',submission_supplier_account_id=None,component_map={c.component_id:self.conn.execute('SELECT key FROM tariff_components WHERE id=?',(c.component_id,)).fetchone()[0] for c in service.components}))
            required = sorted({c.channel_id for c in service.components if c.kind=='metered' and c.channel_id is not None})
            if required:
                channels = {c:self.conn.execute('SELECT key FROM meter_channels WHERE id=?',(c,)).fetchone()[0] for c in required}
                existing = service.service_key=='gas'
                streams.append(dict(stream_id='real-gas' if existing else 'stream-'+service.service_key,household_id=self.household,mode='existing' if existing else 'new',channels=channels,meter_present=True,opening_values={} if existing else {target:'1000.00' for target in channels.values()},baseline_confirmed=False))
        return dict(version=2,migration_id='full-run',source_digest=source.source_digest,cutover_month='2026-09',households=households,accounts=[dict(source_account_key=k,household_id=self.household,account_id='account-'+k,title=k,supplier_account_id=None) for k in accounts],services=services,streams=streams,empty_period_household_id='empty',selected_household_id=self.household)

    def manifest(self):
        return parse_manifest(self.raw)


class MigrationTests(MigrationFixture):
    def test_archive_metadata_is_optional_and_does_not_change_source_digest(self):
        digest = inventory(self.conn).source_digest
        self.conn.execute('DROP TABLE household_archive_status')
        self.conn.commit()
        self.assertEqual(inventory(self.conn).source_digest, digest)
        self.assertFalse(preview(self.conn, self.manifest()).diagnostics)
        db_households.initialize(self.conn)
        self.store.archive_household(self.household)
        self.assertEqual(inventory(self.conn).source_digest, digest)
        proposed = preview(self.conn, self.manifest())
        self.assertIn('archived-destination', {diagnostic.code for diagnostic in proposed.diagnostics})
    def test_future_placeholder_public_save_failure_retry_and_preservation(self):
        # Keep ordinary/fixed services active; metered services are independently
        # covered by the existing metering suite and need no invented endpoints.
        for service in self.raw['services']:
            if service['source_service_key'] in ('gas', 'water', 'electricity'):
                service['cutover_active'] = False
        self.conn.execute("INSERT INTO periods VALUES ('2026-11')")
        self.conn.execute("INSERT INTO account_payments(id,account_key,period,amount,paid_date) VALUES (102,'gas','2026-11','7.00','2026-11-01')")
        self.conn.execute("INSERT INTO periods VALUES ('2026-10')")
        self.conn.commit()
        self.raw['source_digest'] = inventory(self.conn).source_digest
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        periods = HouseholdPeriods(self.store)
        tables = list(SOURCE_FAMILIES) + ['household_migration_' + n for n in ('runs','keys','source_rows','households','streams','charge_facts')] + ['household_' + n for n in ('payments','adjustments','payment_reversals','adjustment_reversals')]
        def preserved():
            return {t: tuple(tuple(r) for r in self.conn.execute('SELECT * FROM ' + t)) for t in tables}
        before = preserved()
        historical = periods.read(self.household, '2026-06')
        gas_settlement = HouseholdLedger(self.store, self.household).get('account-gas')
        # Empty future fallback belongs to the explicitly designated household.
        self.store._desktop_clock = lambda: reporting_day('2026-10')
        empty = periods.editor('empty', '2026-10')
        self.assertIsNone(empty.period_revision)
        self.assertEqual(1, periods.save(empty, ()).revision)
        account = self.store.create_account('empty', 'new')
        plan = self.store.create_plan('garbage', 'new', None, {})
        create_preset_service(self.store, 'empty', 'garbage', 'later', '2026-10', account.account_id, plan.plan_id)
        with self.assertRaises(HouseholdError):
            periods.save(periods.editor('empty', '2026-10'), ())
        for month in ('2026-11', '2026-12'):
            self.store._desktop_clock = lambda: reporting_day(month)
            editor = periods.editor(self.household, month)
            self.assertIsNone(editor.period_revision)
            for projected in editor.quantity_values:
                with self.store.transaction() as conn:
                    _, defaults = read_quantity_defaults(conn, self.household, projected.service_id)
                self.assertEqual(defaults, projected.values)
            inputs = tuple(UtilityPeriodInput(s.service.service_id, quantities=next(q.values for q in editor.quantity_values if q.service_id == s.service.service_id)) for s in editor.services)
            with self.assertRaises(HouseholdError):
                periods.save(editor, (UtilityPeriodInput('foreign'),))
            self.assertEqual(before, preserved())
            with self.assertRaisesRegex(HouseholdError, 'quantity plan'):
                periods.save(editor, inputs)
            self.assertEqual(0, periods.read(self.household, month).revision)
            supported_inputs = tuple(period_input for period_input in inputs if not period_input.quantities)
            def fail_charge(conn, *_args):
                self.assertEqual(1, conn.execute('SELECT revision FROM household_periods WHERE household_id=? AND month=?', (self.household, month)).fetchone()[0])
                raise RuntimeError('injected')
            with patch.object(periods, '_save_charge', side_effect=fail_charge):
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    periods.save(editor, supported_inputs)
            self.assertEqual(0, periods.read(self.household, month).revision)
            self.assertEqual(editor, periods.editor(self.household, month))
            saved = periods.save(editor, supported_inputs)
            self.assertEqual(1, saved.revision)
            self.assertTrue(saved.partial)
            self.assertEqual({'service-garbage'}, {charge.service_id for charge in saved.charges})
            self.assertEqual(before, preserved())
            self.assertEqual(historical, periods.read(self.household, '2026-06'))
            self.assertEqual(gas_settlement, HouseholdLedger(self.store, self.household).get('account-gas'))
        for household, month in (('empty', '2026-05'), (self.household, '2026-06')):
            with self.assertRaisesRegex(HouseholdError, 'cutover'):
                periods.editor(household, month)

    def test_preview_exact_identity_counts_and_reopened_reconciliation(self):
        # Garbage owns a second household in the shared charge month. December
        # independently fans out through an adjustment and a future payment.
        for service in self.raw['services']:
            if service['source_service_key'] in ('garbage', 'unused'):
                service['household_id'] = 'empty'
        for account in self.raw['accounts']:
            if account['source_account_key'] == 'garbage':
                account['household_id'] = 'empty'
        self.conn.execute("INSERT INTO account_payments(id,account_key,period,amount) VALUES (102,'garbage','2026-12','1')")
        self.conn.execute("INSERT INTO tariff_rates VALUES (900,'2027-01-01','5')")
        self.conn.execute("INSERT INTO charge_quantities VALUES ('2026-07',4,'6')")
        self.conn.execute("INSERT INTO tariff_components(id,service_key,key,title,charge_kind,unit,sort_order,active) VALUES (902,'garbage','retired','Retired','quantity','',99,0)")
        self.conn.execute("INSERT INTO charge_quantities VALUES ('2026-06',902,'7')")
        self.conn.commit()
        self.raw['source_digest'] = inventory(self.conn).source_digest
        manifest = self.manifest()
        before = self.conn.total_changes
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        self.assertEqual(before, self.conn.total_changes)
        expected: dict[str, int] = dict.fromkeys(SOURCE_FAMILIES, 0)
        expected.update(utility_services=6, tariff_components=9, tariff_rates=10,
                        quantity_defaults=1, periods=7, charges=5, charge_lines=8,
                        charge_quantities=1, account_payments=5,
                        account_balance_adjustments=2, account_payment_reversals=1,
                        account_balance_adjustment_reversals=1, charge_skips=3,
                        charge_skip_reversals=1)
        self.assertEqual(expected, {r.family: r.target_count for r in prepared.inventory})
        self.assertTrue(all(r.source_count == r.retained_count and r.unexplained_count == 0 for r in prepared.inventory))
        result = apply(self.conn, manifest, prepared)
        self.assertEqual(prepared.inventory, result.inventory)
        reopened = sqlite3.connect(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(result, apply(reopened, manifest, prepared))
        self.assertEqual({(self.household, '2026-12'), ('empty', '2026-12')},
                         {tuple(r) for r in reopened.execute("SELECT household_id,month FROM household_periods WHERE month='2026-12'")})

    def test_invalid_preview_has_diagnostics_without_executable_target_claim(self):
        self.raw['services'] = self.raw['services'][:-1]
        with patch('adapters.household_migration.preparation._proposed_target_counts', side_effect=AssertionError('Invalid mapping must not predict')):
            prepared = preview(self.conn, self.manifest())
        self.assertTrue(prepared.diagnostics)
        self.assertTrue(all(row.target_count == 0 for row in prepared.inventory))

    def test_reconciliation_rejects_missing_and_excess_identity_counts(self):
        from adapters.household_migration import transfer
        for account in self.raw['accounts']:
            if account['source_account_key'] == 'unused-account':
                account['household_id'] = 'empty'
        self.conn.execute("INSERT INTO account_payments(id,account_key,period,amount) VALUES (102,'unused-account','2026-06','1')")
        self.conn.commit()
        self.raw['source_digest'] = inventory(self.conn).source_digest
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        record = transfer._record_key
        for excess in (False, True):
            def record_incomplete(conn, mapping, table, row, target, identity):
                # Keep the other identity for this same source period: the old
                # at-least-one coverage check alone cannot detect the omission.
                if not excess and table == 'periods' and identity == ('empty', '2026-06'):
                    return
                record(conn, mapping, table, row, target, identity)
            def corrupt(phase):
                if excess and phase == 'during_reconciliation':
                    self.conn.execute("INSERT INTO household_migration_keys VALUES (?,?,?,?,?)", (manifest.migration_id, 'accounts', 'unexpected', 'household_accounts', 'unexpected'))
            with self.subTest(excess=excess), patch.object(transfer, '_record_key', side_effect=record_incomplete), self.assertRaisesRegex(MigrationError, 'identity count mismatch'):
                apply(self.conn, manifest, prepared, failure_injector=corrupt)
            self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])
            self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_migration_keys').fetchone()[0])

    def test_full_universe_public_outputs_accounting_restart_and_repeat(self):
        manifest = self.manifest()
        source = inventory(self.conn)
        before = SourcePeriodFixtureReader(self.factory)
        details = {m:before.get_period_details(m) for m in before.list_periods()}
        projections = {m:before.get_utilities(m) for m in before.list_periods()}
        ledger = {a.source_account_key:read_source_account_ledger(self.conn, a.source_account_key) for a in manifest.accounts}
        source_workbook = build_periods_workbook(tuple(d for d in details.values() if d is not None), (), '2026-01', '2026-12')
        real = MeterStore(self.factory).load_stream('real-gas')
        prepared = preview(self.conn,manifest)
        self.assertEqual((),prepared.diagnostics)
        result = apply(self.conn,manifest,prepared)
        self.assertTrue(result.completed)
        self.assertEqual(set(SOURCE_FAMILIES),{r.family for r in result.inventory})
        self.assertEqual(0,sum(r.unexplained_count for r in result.inventory))
        for table in source.tables:
            if table.name in SOURCE_FAMILIES:
                self.assertEqual(table.count,self.conn.execute('SELECT count(*) FROM household_migration_source_rows WHERE source_table=?',(table.name,)).fetchone()[0])
        target = HouseholdPeriodReader(HouseholdPeriods(self.store),self.household)
        for month,source_details in details.items():
            translated = target.get_period_details(month)
            assert source_details is not None and translated is not None
            self.assertEqual(source_details.calculated_total,translated.calculated_total)
            self.assertEqual(source_details.billed_total,translated.billed_total)
            self.assertEqual(build_quick_report(source_details),build_quick_report(translated))
            for original,imported in zip(projections[month],target.get_utilities(month),strict=True):
                self.assertEqual(replace(original,key='service-'+original.key,account_key='account-'+original.account_key),imported)
        for account in manifest.accounts:
            self.assertEqual(ledger[account.source_account_key],HouseholdLedger(self.store,self.household).get(account.account_id))
        target_workbook = build_periods_workbook(tuple(target.get_period_details(m) for m in details), (), '2026-01', '2026-12')
        # Workbook output is a distinct consumer of readings, saved line snapshots,
        # details status and money; compare every cell after identity translation.
        service_ids = {s.source_service_key:s.service_id for s in manifest.services}
        self.assertEqual(set(source_workbook.sheetnames) | {'Ідентичності'},set(target_workbook.sheetnames))
        for source_sheet in source_workbook:
            target_sheet = target_workbook[source_sheet.title]
            original_rows = list(source_sheet.values)
            target_rows = list(target_sheet.values)
            if source_sheet.title == 'Про експорт':
                self.assertEqual(('Формат експорту', '5'),target_rows[0])
                self.assertEqual(('Оселя ID',self.household),target_rows[3])
                self.assertEqual(('Оселя','Imported home'),target_rows[4])
                self.assertEqual(original_rows[-1],target_rows[-1])
                continue
            for row_index, row in enumerate(original_rows):
                # Service identities occupy column B in the three detail sheets.
                if source_sheet.title in ('Нарахування', 'Показники', 'Рядки нарахувань') and row_index >= 4:
                    values = list(row)
                    if isinstance(values[1], str) and values[1] in service_ids:
                        values[1] = service_ids[values[1]]
                    original_rows[row_index] = tuple(values)
            self.assertEqual(original_rows,target_rows,source_sheet.title)
        self.assertEqual(real,MeterStore(self.factory).load_stream('real-gas'))
        self.assertIn('2026-05',HouseholdPeriods(self.store).list_periods('empty'))
        self.assertIn('2026-07',target.list_periods())
        self.assertIn('2026-08',target.list_periods())
        db.init_db(self.path)
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)
        self.assertEqual(result,apply(self.conn,manifest,prepared))
        with sqlite3.connect(self.path) as reopened:
            self.assertEqual(result,apply(reopened,manifest,prepared))
        HouseholdLedger(self.store,self.household).append_account_payment('account-gas','2026-09',Decimal(1),'2026-09-01')
        self.assertEqual(result,apply(self.conn,manifest,prepared))
        with self.assertRaises(MigrationError):
            apply(self.conn,replace(manifest,migration_id='different'),prepared)

    def test_archive_and_copied_financial_rows_match_independent_values(self):
        source_rows = {table:tuple(tuple(row) for row in self.conn.execute('SELECT * FROM '+table)) for table in SOURCE_FAMILIES}
        manifest = self.manifest()
        apply(self.conn,manifest,preview(self.conn,manifest))
        def decode(value):
            kind,*parts=value
            if kind=='null':
                return None
            if kind=='sequence':
                return tuple(decode(item) for item in parts[0])
            if kind=='int':
                return int(parts[0])
            if kind=='float':
                return float.fromhex(parts[0])
            if kind=='blob':
                return bytes.fromhex(parts[0])
            return parts[0]
        for table, rows in source_rows.items():
            archived=tuple(decode(json.loads(row[0])) for row in self.conn.execute('SELECT payload FROM household_migration_source_rows WHERE source_table=?',(table,)))
            self.assertCountEqual(rows,archived,table)
        for row in self.conn.execute('SELECT * FROM charges'):
            target=self.conn.execute('SELECT calculated,billed,obligation_basis FROM household_charges WHERE month=? AND service_id=?',(row['period'],'service-'+row['service_key'])).fetchone()
            obligation=self.conn.execute('SELECT obligation_basis FROM utility_services WHERE key=?',(row['service_key'],)).fetchone()[0]
            self.assertEqual((row['calculated'],row['billed'],obligation),tuple(target))
        for row in self.conn.execute('SELECT * FROM charge_lines'):
            target=self.conn.execute('SELECT line_index,component_key,title,charge_kind,unit,quantity,rate,amount,interval_start,interval_end FROM household_charge_lines WHERE month=? AND service_id=? AND line_index=?',(row['period'],'service-'+row['service_key'],row['line_index'])).fetchone()
            self.assertEqual(tuple(row)[2:],tuple(target))
        for source,target,key,fields in (
            ('account_payments','household_payments','id',('amount','paid_date')),
            ('account_balance_adjustments','household_adjustments','id',('amount','reason','created_at')),
            ('account_payment_reversals','household_payment_reversals','payment_id',('reason','created_at')),
            ('account_balance_adjustment_reversals','household_adjustment_reversals','adjustment_id',('reason','created_at')),
            ('charge_skip_reversals','household_skip_reversals','skip_id',('reason','created_at')),
        ):
            for row in self.conn.execute('SELECT * FROM '+source):
                # The persisted identity map is inspected as data, without the
                # production deterministic-ID encoder supplying expected values.
                matches=[entry for entry in self.conn.execute('SELECT source_pk,target_id FROM household_migration_keys WHERE source_table=?',(source,)) if decode(json.loads(entry['source_pk']))==(row[key],)]
                self.assertEqual(1,len(matches))
                identity=json.loads(matches[0]['target_id'])
                copied=self.conn.execute('SELECT '+','.join(fields)+' FROM '+target+' WHERE fact_id=?',(identity,)).fetchone()
                self.assertEqual(tuple(row[field] for field in fields),tuple(copied))

    def test_atomic_failure_phases_restore_all_rows_and_selection(self):
        manifest = self.manifest()
        prepared = preview(self.conn,manifest)
        snapshot = tuple(self.conn.iterdump())
        for phase in ('after_first_charge','midway_ledger','after_endpoints','during_reconciliation','before_completion'):
            def fail(current):
                if current == phase:
                    raise RuntimeError(phase)
            with self.assertRaisesRegex(RuntimeError,phase):
                apply(self.conn,manifest,prepared,failure_injector=fail)
            self.assertEqual(snapshot,tuple(self.conn.iterdump()))
            self.assertFalse(self.conn.in_transaction)
        apply(self.conn,manifest,prepared)

    def test_changed_check_and_unique_constraints_reject_in_preview(self):
        script='\n'.join(self.conn.iterdump())
        for table,old,new in (
            ('utility_services', "CHECK (billing_mode IN ('calculated', 'billed_only'))", "CHECK (billing_mode IN ('calculated', 'billed_only', 'other'))"),
            ('meter_channels', 'UNIQUE(service_key, key)', 'UNIQUE(service_key, key, title)'),
        ):
            definition=self.conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]
            self.assertIn(old,definition)
            changed=script.replace(definition,definition.replace(old,new),1)
            self.assertNotEqual(script,changed)
            with sqlite3.connect(':memory:') as copied:
                copied.executescript(changed)
                prepared=preview(copied,self.manifest())
                self.assertIn('schema-mismatch',{d.code for d in prepared.diagnostics})
                self.assertEqual(0,copied.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])

    def test_stale_preview_and_unknown_schema_refuse_before_writes(self):
        manifest = self.manifest()
        prepared = preview(self.conn,manifest)
        self.conn.execute("UPDATE meter_readings SET value='121' WHERE channel_id=(SELECT id FROM meter_channels WHERE service_key='electricity' AND key='night')")
        self.conn.commit()
        with self.assertRaises(MigrationError):
            apply(self.conn,manifest,prepared)
        self.assertEqual(0,self.conn.execute('SELECT count(*) FROM household_migration_runs').fetchone()[0])
        self.conn.execute('CREATE TABLE unexpected(id INTEGER PRIMARY KEY)')
        self.conn.commit()
        with self.assertRaisesRegex(MigrationError,'unknown'):
            preview(self.conn,manifest)

    def test_one_source_period_copies_to_every_owning_household(self):
        # Split an independent account/service into a second household; shared
        # accounts stay together. Both have source facts in the same month.
        self.raw['households'].append(dict(household_id='second',name='Second',address=None))
        for account in self.raw['accounts']:
            if account['source_account_key']=='electricity':
                account['household_id']='second'
        for service in self.raw['services']:
            if service['source_service_key']=='electricity':
                service['household_id']='second'
        for stream in self.raw['streams']:
            if stream['stream_id']=='stream-electricity':
                stream['household_id']='second'
        self.conn.execute("INSERT INTO account_payments(id,account_key,period,amount,paid_date) VALUES (102,'electricity','2026-12','1','2026-12-01')")
        self.conn.commit()
        self.raw['source_digest'] = inventory(self.conn).source_digest
        for service in self.raw['services']:
            service['cutover_active'] = False
        manifest = self.manifest()
        apply(self.conn,manifest,preview(self.conn,manifest))
        periods = HouseholdPeriods(self.store)
        self.store._desktop_clock = lambda: reporting_day('2026-12')
        for household in ('second', self.household):
            editor = periods.editor(household, '2026-12')
            self.assertIsNone(editor.period_revision)
            self.assertEqual(1, periods.save(editor, ()).revision)
        self.assertEqual(2,self.conn.execute("SELECT count(*) FROM household_migration_keys WHERE source_table='periods' AND target_id LIKE '%2026-06%'").fetchone()[0])
        self.assertEqual({'second',self.household},{r[0] for r in self.conn.execute("SELECT household_id FROM household_periods WHERE month='2026-06'")})


if __name__ == '__main__':
    unittest.main()
