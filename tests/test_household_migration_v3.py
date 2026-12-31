"""Isolated v3 transfer development checks."""
import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import db_household_migration
import db_households
from adapters.household_migration import apply, inventory, preview
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.household_target_rebuild import rebuild
from application.household_storage import NewPaymentAccount
from composition import build_desktop_workflow
from core.household_migration import (
    SOURCE_FAMILIES,
    MigrationError,
    mapping_digest,
    parse_manifest,
    serialize_manifest,
)
from core.households import HouseholdError
from core.service_catalogue import ProviderCutoff
from presentation.quick_report import build_quick_report
from tests.household_records import streams
from tests.test_household_migration import MigrationFixture
from tests.test_normalized_periods import SourcePeriodFixtureReader


class MigrationV3Tests(MigrationFixture):
    def test_tariff_edges_allow_fan_in_only_for_tariffs(self):
        self.conn.execute("INSERT INTO household_migration_runs VALUES ('run','s','m','2026-09',3,'{}',0)")
        edge = 'INSERT INTO household_migration_keys VALUES (?,?,?,?,?)'
        self.conn.execute(edge, ('run', 'tariff_components', 'source1', 'household_plan_components', 'target'))
        self.conn.execute(edge, ('run', 'tariff_components', 'source2', 'household_plan_components', 'target'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(edge, ('run', 'tariff_components', 'source1', 'household_plan_components', 'target'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(edge, ('run', 'charges', 'source3', 'household_plan_components', 'target'))
        self.conn.execute(edge, ('run', 'charges', 'source1', 'household_charges', 'charge'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(edge, ('run', 'charges', 'source2', 'household_charges', 'charge'))
        self.conn.rollback()

    def test_reopen_rejects_modified_target_uniqueness_predicate(self):
        self.conn.execute('DROP INDEX household_migration_keys_target_unique')
        self.conn.execute("CREATE UNIQUE INDEX household_migration_keys_target_unique ON household_migration_keys(target_table,target_id) WHERE target_table <> 'household_plan_components'")
        with self.assertRaises(HouseholdError):
            db_household_migration.initialize(self.conn)
        self.conn.rollback()

    def test_rebuild_rolls_back_failure_and_preserves_source(self):
        provider, = self.conn.execute(
            'SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?',
            (self.supplier_account,),
        ).fetchone()
        offset = self.store.save_reporting_offset(-2, 0)
        override = self.store.save_reporting_offset(0, 0, provider_id=provider)
        opening = self.store.reporting_month(self.household).month
        before = tuple(self.conn.iterdump())
        def fail(phase):
            if phase == 'after_drop':
                raise RuntimeError('injected')
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            rebuild(self.conn, failure_injector=fail)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        source = inventory(self.conn).source_digest
        self.store.archive_household(self.household)
        for _ in range(2):
            rebuild(self.conn)
            snapshot = inventory(self.conn)
            self.assertEqual(source, snapshot.source_digest)
            self.assertEqual(snapshot.archived_households, (self.household,))
            tables = {table.name: table.count for table in snapshot.tables}
            self.assertEqual(tables['household_terminal_settlements'], 0)
            self.assertEqual(tables['household_partial_periods'], 0)
            self.assertEqual(offset, self.store.reporting_offset())
            self.assertEqual(override, self.store.reporting_offset(provider))
            self.assertEqual(opening, self.conn.execute(
                'SELECT month FROM household_reporting_openings WHERE household_id=?', (self.household,),
            ).fetchone()[0])

    def v3_manifest(self):
        data = self.raw
        data['version'] = 3
        data['providers'] = [dict(provider_id='v3-provider', name='Provider')]
        data['catalog_services'] = []
        data['provider_services'] = []
        data['tariffs'] = []
        data['supplier_accounts'] = []
        for account in data['accounts']:
            personal = 'personal-' + account['source_account_key']
            account['supplier_account_id'] = personal
            data['supplier_accounts'].append(dict(supplier_account_id=personal, household_id=account['household_id'],
                                                  provider_id='v3-provider', account_number=personal))
        for service in data['services']:
            key = service['source_service_key']
            catalog = 'catalog-' + key
            service.update(catalog_service_id=catalog, provider_id='v3-provider',
                           cutover_method='monthly_amount', cutover_plan_id=None)
            data['catalog_services'].append(dict(catalog_service_id=catalog, title=key))
            data['provider_services'].append(dict(provider_id='v3-provider', catalog_service_id=catalog))
            data['tariffs'].append(dict(plan_id=service['plan_id'], provider_id='v3-provider',
                                        catalog_service_id=catalog, name=key, source_service_keys=[key], fixed_rates={}))
        for stream in data['streams']:
            stream['display_name'] = stream['stream_id']
        self.conn.execute("UPDATE utility_meter_metadata SET name='real-gas' WHERE stream_id='real-gas'")
        self.conn.commit()
        data['source_digest'] = inventory(self.conn).source_digest
        return parse_manifest(data)

    def test_explicit_entities_and_monthly_cutover(self):
        service, _ = self.fixed_distribution_mapping('2026-06-01')
        for stream in self.raw['streams']:
            stream['historical_episode'] = None
        manifest = self.manifest()
        canonical = json.dumps(self.raw, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual(canonical, serialize_manifest(manifest))
        self.assertEqual(manifest, parse_manifest(canonical))
        self.assertEqual(hashlib.sha256(canonical.encode()).hexdigest(), mapping_digest(manifest))
        for value in (False, 1, 'true', None):
            with self.subTest(value=value):
                service['fixed_from_first_saved_month'] = value
                with self.assertRaisesRegex(MigrationError, 'expected literal true'):
                    self.manifest()
        del service['fixed_from_first_saved_month']
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        result = apply(self.conn, manifest, prepared)
        self.assertTrue(result.completed)
        self.assertEqual(len(manifest.catalog_services), self.conn.execute('SELECT count(*) FROM utility_catalog_services').fetchone()[0])
        self.assertEqual(len(manifest.supplier_accounts), self.conn.execute("SELECT count(*) FROM metering_supplier_accounts WHERE supplier_id='v3-provider'").fetchone()[0])
        assignments, _ = self.store.histories(self.household, service['service_id'])
        self.assertEqual([('2026-06', service['plan_id']), (manifest.cutover_month, 'fixed-distribution')],
                         [(row.effective_month, row.plan_id) for row in assignments])

    def fixed_distribution_mapping(self, effective_from):
        self.v3_manifest()
        service = next(row for row in self.raw['services'] if row['source_service_key'] == 'gas_dist')
        service.update(cutover_method='fixed', cutover_plan_id='fixed-distribution')
        tariff = dict(plan_id='fixed-distribution', provider_id=service['provider_id'],
                      catalog_service_id=service['catalog_service_id'], name='Fixed distribution',
                      source_service_keys=[], fixed_rates={effective_from: '130.58'})
        self.raw['tariffs'].append(tariff)
        return service, tariff

    def test_fixed_distribution_from_first_saved_month_preserves_saved_charges(self):
        month = '2026-06'
        service, tariff = self.fixed_distribution_mapping('2026-07-01')
        default = self.manifest()
        service['fixed_from_first_saved_month'] = True
        manifest = self.manifest()
        self.assertEqual(manifest, parse_manifest(serialize_manifest(manifest)))
        self.assertNotEqual(mapping_digest(default), mapping_digest(manifest))
        before = tuple(self.conn.iterdump())
        rejected = preview(self.conn, manifest)
        self.assertIn(('cutover-plan', service['service_id']),
                      {(d.code, d.location) for d in rejected.diagnostics})
        with self.assertRaisesRegex(MigrationError, 'Stale or invalid'):
            apply(self.conn, manifest, rejected)
        self.assertEqual(before, tuple(self.conn.iterdump()))

        tariff['fixed_rates'] = {month + '-01': '130.58'}
        manifest = self.manifest()
        source = SourcePeriodFixtureReader(self.factory)
        original = source.get_period_details(month)
        assert original is not None
        original_detail = next(row for row in original.utilities if row.service_key == 'gas_dist')
        original_projection = next(row for row in source.get_utilities(month) if row.key == 'gas_dist')
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        self.assertTrue(apply(self.conn, manifest, prepared).completed)

        workflow = build_desktop_workflow(self.factory)
        workflow.select_household(self.household)
        assignments, activity = workflow.service_histories(service['service_id'])
        self.assertEqual([(m, 'fixed-distribution', 'fixed') for m in (month, manifest.cutover_month)],
                         [(row.effective_month, row.plan_id, row.billing_method) for row in assignments])
        self.assertEqual([manifest.cutover_month], [row.effective_month for row in activity])
        resolved = workflow.resolve_service(service['service_id'], manifest.cutover_month)
        self.assertEqual(assignments[-1], resolved.assignment)
        plans = {row.plan_id: row for row in self.store.list_service_tariff_plans(
            service['provider_id'], service['catalog_service_id'],
        )}
        fixed_component, = plans['fixed-distribution'].components
        rate, = fixed_component.rates
        self.assertEqual((month + '-01', Decimal('130.58')), (rate.effective_from, rate.value))

        target = HouseholdPeriodReader(HouseholdPeriods(self.store), self.household)
        historical = target.get_period_details(month)
        assert historical is not None
        detail = next(row for row in historical.utilities if row.service_key == service['service_id'])
        self.assertEqual(original_detail.lines, detail.lines)
        projection = next(row for row in target.get_utilities(month) if row.key == service['service_id'])
        self.assertEqual(replace(original_projection, key=service['service_id'], account_key='account-gas_dist'),
                         projection)
        snapshot = self.conn.execute(
            'SELECT plan_id,billing_method,assignment_month FROM household_charges WHERE month=? AND service_id=?',
            (month, service['service_id']),
        ).fetchone()
        self.assertEqual((service['plan_id'], 'legacy_quantity', month), tuple(snapshot))

    def test_split_gas_accounts_preserve_historical_evidence_and_cutover_links(self):
        self.conn.execute("UPDATE accounts SET account_number='historical-gas-payment' WHERE service_name='gas'")
        self.conn.execute("UPDATE accounts SET account_number='historical-gas-reading' WHERE service_name='gas_dist'")
        self.conn.execute("UPDATE utility_services SET reading_account_key='gas_dist' WHERE key='gas'")
        self.conn.commit()
        self.v3_manifest()
        self.raw['providers'].append(dict(provider_id='distribution', name='Gas Distribution'))
        for row in self.raw['provider_services'] + self.raw['tariffs'] + self.raw['services']:
            if row['catalog_service_id'] == 'catalog-gas_dist':
                row['provider_id'] = 'distribution'
        for account in self.raw['supplier_accounts']:
            if account['supplier_account_id'] == 'personal-gas_dist':
                account['provider_id'] = 'distribution'
        for service in self.raw['services']:
            if service['source_service_key'] == 'gas':
                service['submission_supplier_account_id'] = 'personal-gas_dist'
                service.update(cutover_method='metered', cutover_plan_id=service['plan_id'])

        manifest = self.manifest()
        month = '2026-06'
        source = SourcePeriodFixtureReader(self.factory)
        original_details = source.get_period_details(month)
        assert original_details is not None
        original_gas = next(row for row in source.get_utilities(month) if row.key == 'gas')
        before = tuple(self.conn.iterdump())
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.assertTrue(apply(self.conn, manifest, prepared).completed)

        target = HouseholdPeriodReader(HouseholdPeriods(self.store), self.household)
        historical = target.get_period_details(month)
        assert historical is not None
        gas_detail = next(row for row in historical.utilities if row.service_key == 'service-gas')
        self.assertEqual(('historical-gas-payment', 'historical-gas-reading', 'gas_dist'),
                         (gas_detail.account_number, gas_detail.reading_account_number, gas_detail.reading_account_key))
        self.assertEqual(build_quick_report(original_details), build_quick_report(historical))
        imported_gas = next(row for row in target.get_utilities(month) if row.key == 'service-gas')
        self.assertEqual(replace(original_gas, key='service-gas', account_key='account-gas'), imported_gas)

        gas = self.store.resolve_service(self.household, 'service-gas', manifest.cutover_month).assignment
        distribution = self.store.resolve_service(
            self.household, 'service-gas_dist', manifest.cutover_month,
        ).assignment
        self.assertEqual(('v3-provider', 'account-gas', 'personal-gas_dist'),
                         (gas.provider_id, gas.account_id, gas.submission_supplier_account_id))
        self.assertEqual(('distribution', 'account-gas_dist', None),
                         (distribution.provider_id, distribution.account_id,
                          distribution.submission_supplier_account_id))
        historical_assignments = self.conn.execute(
            """SELECT assignment.effective_month, account.supplier_account_id,
                      assignment.submission_supplier_account_id
               FROM household_assignments AS assignment
               JOIN household_accounts AS account USING (household_id, account_id)
               WHERE assignment.household_id=? AND assignment.service_id='service-gas'
               ORDER BY assignment.effective_month""",
            (self.household,),
        )
        self.assertEqual([(m, 'personal-gas', 'personal-gas_dist') for m in (month, manifest.cutover_month)],
                         [tuple(row) for row in historical_assignments])
        charge = self.conn.execute(
            """SELECT payment_supplier_account_id, submission_supplier_account_id
               FROM household_charges WHERE household_id=? AND month=? AND service_id='service-gas'""",
            (self.household, month),
        ).fetchone()
        self.assertEqual(('personal-gas', 'personal-gas_dist'), tuple(charge))

        workflow = build_desktop_workflow(self.factory)
        context = workflow.select_household(self.household)
        service = next(service for service in workflow.list_services() if service.service_id == 'service-gas')
        before = workflow.resolve_service(service.service_id, manifest.cutover_month)
        offering = self.conn.execute(
            'SELECT offering_id FROM utility_assignment_metadata WHERE household_id=? AND service_id=? AND effective_month=?',
            (self.household, service.service_id, manifest.cutover_month),
        ).fetchone()[0]
        self.assertIsNotNone(offering)
        draft = NewPaymentAccount('New gas payment account', 'v3-provider', '003')
        workflow.confirm_account_replacement(workflow.preview_account_replacement(context, service, manifest.cutover_month, draft))
        db_households.initialize(self.conn)
        reopened = build_desktop_workflow(self.factory)
        after = reopened.resolve_service(service.service_id, manifest.cutover_month)
        self.assertNotEqual(before.assignment.account_id, after.assignment.account_id)
        self.assertEqual(before.measurement_bindings, after.measurement_bindings)
        self.assertEqual(before.assignment.submission_supplier_account_id, after.assignment.submission_supplier_account_id)
        self.assertEqual((offering, after.assignment.account_id), tuple(self.conn.execute(
            'SELECT offering_id,account_id FROM utility_assignment_metadata WHERE household_id=? AND service_id=? AND effective_month=?',
            (self.household, service.service_id, manifest.cutover_month),
        ).fetchone()))
        historical = target.get_period_details(month)
        assert historical is not None
        self.assertEqual(gas_detail, next(row for row in historical.utilities if row.service_key == 'service-gas'))


    def test_provider_cutoff_revalidates_v3_planned_memberships_and_inactive_assignments(self):
        self.conn.execute("INSERT INTO metering_suppliers VALUES ('v3-provider','Provider')")
        self.conn.commit()
        self.v3_manifest()
        self.raw['services'][0]['cutover_active'] = False
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        cutoff = ProviderCutoff('v3-provider', None, '2026-09')
        self.store.commit_provider_cutoff(self.store.prepare_provider_cutoff(cutoff))
        snapshot = inventory(self.conn)
        self.assertEqual(manifest.source_digest, snapshot.source_digest)
        self.assertEqual((cutoff,), snapshot.provider_cutoffs)
        rejected = preview(self.conn, manifest)
        self.assertEqual({service.service_id for service in manifest.services},
                         {d.location for d in rejected.diagnostics if d.code == 'closed-provider-service'})
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(MigrationError, 'Stale or invalid'):
            apply(self.conn, manifest, prepared)
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_cutover_dashboard_skips_previous_editor_and_retains_future_notice(self):
        manifest = self.v3_manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        now = [datetime(2026, 9, 15)]
        workflow = build_desktop_workflow(self.factory, clock=lambda: now[0])
        workflow.select_household(self.household)
        service = next(item for item in manifest.services if item.source_service_key == 'gas')
        cutoff = ProviderCutoff('v3-provider', service.catalog_service_id, '2026-10')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        workflow.dashboard()
        notice, = workflow.provider_availability_notices(self.household)
        self.assertEqual((service.service_id, '2026-10'), (notice.service_id, notice.switch_month))

        def charges_before(month):
            return tuple(tuple(row) for row in self.conn.execute(
                'SELECT * FROM household_charges WHERE household_id=? AND month<? ORDER BY month,service_id',
                (self.household, month),
            ))

        history = charges_before('2026-09')
        self.assertTrue(history)
        september_amounts = {
            item.service_id: str(20 + index)
            for index, item in enumerate(manifest.services) if item.cutover_active
        }
        now[0] = datetime(2026, 10, 15)
        september = workflow.period_form('2026-09')
        workflow.submit_period(september.submission({
            f'{identity}.billed': amount for identity, amount in september_amounts.items()
        }))
        preceding = charges_before('2026-10')
        october_amounts = {identity: '35' for identity in september_amounts if identity != service.service_id}
        self.assertIn('service-electricity', october_amounts)
        now[0] = datetime(2026, 11, 15)
        october = workflow.period_form('2026-10')
        workflow.submit_period(october.submission({
            f'{identity}.billed': amount for identity, amount in october_amounts.items()
        }))

        for month, expected in (('2026-09', september_amounts), ('2026-10', october_amounts)):
            rows = self.conn.execute(
                'SELECT service_id,provider_id,billed FROM household_charges WHERE household_id=? AND month=?',
                (self.household, month),
            )
            self.assertEqual({(identity, 'v3-provider', amount) for identity, amount in expected.items()},
                             {tuple(row) for row in rows})
        self.assertEqual(history, charges_before('2026-09'))
        self.assertEqual(preceding, charges_before('2026-10'))

    def test_cutover_closure_cannot_amend_migrated_continuation_endpoint(self):
        self.v3_manifest()
        gas = next(service for service in self.raw['services'] if service['source_service_key'] == 'gas')
        gas.update(cutover_method='metered', cutover_plan_id=gas['plan_id'])
        manifest = self.manifest()
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        apply(self.conn, manifest, prepared)
        workflow = build_desktop_workflow(self.factory, clock=lambda: datetime(2026, 9, 15))
        cutoff = ProviderCutoff('v3-provider', gas['catalog_service_id'], '2026-09')
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(ValueError, 'precedes migration cutover'):
            workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        self.assertEqual(before, tuple(self.conn.iterdump()))
        workflow.select_household(self.household)
        measured = streams(workflow)
        for service in manifest.services:
            if service.cutover_active:
                workflow.submit_activity(workflow.activity_form(service.service_id, '2026-09', active=False))
        self.assertEqual(measured, streams(workflow))
        workflow.archive_household(workflow.enter_household_management(), self.household)

    def test_late_failure_rolls_back_created_entities(self):
        manifest = self.v3_manifest()
        def fail(phase):
            if phase == 'after_first_charge':
                raise RuntimeError('late failure')
        before = tuple(self.conn.iterdump())
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        with self.assertRaisesRegex(RuntimeError, 'late failure'):
            apply(self.conn, manifest, prepared, failure_injector=fail)
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_v3_invalid_mappings_are_rejected_before_writes(self):
        manifest = self.v3_manifest()
        account = manifest.supplier_accounts[0]
        stream = next(row for row in manifest.streams if row.mode == 'new')
        gas = next(row for row in manifest.services if row.source_service_key == 'gas')
        foreign = replace(account, supplier_account_id='foreign-submission', household_id='empty')
        mismatched_payment = replace(
            manifest,
            providers=manifest.providers + (replace(manifest.providers[0], provider_id='other-provider'),),
            supplier_accounts=tuple(
                replace(row, provider_id='other-provider') if row.supplier_account_id == 'personal-gas' else row
                for row in manifest.supplier_accounts
            ),
        )
        invalid = (
            ('missing-provider', replace(manifest, providers=()), 'supplier-account-reference'),
            ('account-provider', replace(manifest, supplier_accounts=(replace(account, provider_id='wrong'),) + manifest.supplier_accounts[1:]), 'supplier-account-reference'),
            ('meter-evidence', replace(manifest, streams=tuple(replace(row, opening_values=()) if row == stream else row for row in manifest.streams)), 'opening-coverage'),
            ('paying-provider', mismatched_payment, 'supplier-account-reference'),
        )
        for submission in ('missing-submission', foreign.supplier_account_id):
            services = tuple(
                replace(row, submission_supplier_account_id=submission) if row == gas else row
                for row in manifest.services
            )
            mapping = replace(manifest, services=services, supplier_accounts=manifest.supplier_accounts + (foreign,))
            invalid += ((submission, mapping, 'supplier-account-reference'),)
        for label, mapping, code in invalid:
            with self.subTest(label=label):
                before = tuple(self.conn.iterdump())
                rejected = preview(self.conn, mapping)
                self.assertIn(code, {diagnostic.code for diagnostic in rejected.diagnostics})
                self.assertEqual(before, tuple(self.conn.iterdump()))
                with self.assertRaisesRegex(MigrationError, 'Stale or invalid'):
                    apply(self.conn, mapping, rejected)
                self.assertEqual(before, tuple(self.conn.iterdump()))
        self.conn.execute("INSERT INTO metering_suppliers VALUES ('v3-provider','Provider')")
        self.conn.execute(
            "INSERT INTO metering_supplier_accounts VALUES ('personal-gas',?,'v3-provider','conflicting-number')",
            (self.household,),
        )
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        rejected = preview(self.conn, manifest)
        self.assertIn(('identity-mismatch', 'personal-gas'),
                      {(d.code, d.location) for d in rejected.diagnostics})
        with self.assertRaisesRegex(MigrationError, 'Stale or invalid'):
            apply(self.conn, manifest, rejected)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.conn.execute("UPDATE metering_suppliers SET name='Conflicting name' WHERE supplier_id='v3-provider'")
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        self.assertIn(('identity-mismatch', 'v3-provider'),
                      {(d.code, d.location) for d in preview(self.conn, manifest).diagnostics})
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_two_source_services_keep_all_shared_tariff_edges(self):
        manifest = self.v3_manifest()
        row = dict(self.conn.execute("SELECT * FROM utility_services WHERE key='garbage'").fetchone())
        row['key'] = 'garbage2'
        row['sort_order'] = 997
        row['account_key'] = 'garbage2-account'
        row['reading_account_key'] = 'garbage2-account'
        self.conn.execute("INSERT INTO accounts(service_name,account_number) VALUES ('garbage2-account','2')")
        self.conn.execute('INSERT INTO utility_services (' + ','.join(row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        component = dict(self.conn.execute("SELECT * FROM tariff_components WHERE service_key='garbage' AND active=1").fetchone())
        original_id = component['id']
        component.update(id=998, service_key='garbage2')
        self.conn.execute('INSERT INTO tariff_components (' + ','.join(component) + ') VALUES (' + ','.join('?' for _ in component) + ')', tuple(component.values()))
        self.conn.execute('INSERT INTO tariff_rates SELECT 998,effective_from,value FROM tariff_rates WHERE component_id=?', (original_id,))
        self.conn.commit()
        original = next(row for row in manifest.services if row.source_service_key == 'garbage')
        account = next(row for row in manifest.accounts if row.source_account_key == 'garbage')
        personal = next(row for row in manifest.supplier_accounts if row.supplier_account_id == account.supplier_account_id)
        second_account = replace(account, source_account_key='garbage2-account', household_id='empty', account_id='account-garbage2', supplier_account_id='personal-garbage2')
        second_personal = replace(personal, household_id='empty', supplier_account_id='personal-garbage2', account_number='2')
        original = replace(original, cutover_method='fixed', cutover_plan_id=original.plan_id)
        second = replace(original, source_service_key='garbage2', household_id='empty', service_id='service-garbage2', component_map=(('998', 'monthly'),))
        tariffs = tuple(replace(row, source_service_keys=('garbage', 'garbage2')) if row.plan_id == original.plan_id else row for row in manifest.tariffs)
        manifest = replace(manifest, source_digest=inventory(self.conn).source_digest, services=tuple(original if row.source_service_key == 'garbage' else row for row in manifest.services) + (second,), tariffs=tariffs, accounts=manifest.accounts + (second_account,), supplier_accounts=manifest.supplier_accounts + (second_personal,))
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        result = apply(self.conn, manifest, prepared)
        self.assertEqual(result, apply(self.conn, manifest, prepared))
        rows = self.conn.execute("SELECT source_table,target_id FROM household_migration_keys WHERE target_table IN ('household_plan_components','household_plan_rates')").fetchall()
        self.assertEqual(2, sum(row[0] == 'tariff_components' and original.plan_id in row[1] for row in rows))
        self.assertEqual(2, sum(row[0] == 'tariff_rates' and original.plan_id in row[1] for row in rows))
        subscriptions = self.conn.execute("SELECT household_id,catalog_service_id FROM household_services WHERE service_id IN (?,?) ORDER BY household_id", (original.service_id, second.service_id)).fetchall()
        self.assertEqual({self.household, 'empty'}, {row[0] for row in subscriptions})
        self.assertEqual({original.catalog_service_id}, {row[1] for row in subscriptions})
        selected_plans = self.conn.execute("SELECT plan_id FROM household_assignments WHERE effective_month=? AND service_id IN (?,?)", (manifest.cutover_month, original.service_id, second.service_id)).fetchall()
        self.assertEqual([original.plan_id, original.plan_id], sorted(row[0] for row in selected_plans))
        source_before = {name: tuple(tuple(row) for row in self.conn.execute('SELECT * FROM ' + name)) for name in SOURCE_FAMILIES if name not in ('household_schema_versions', 'household_write_scope', 'metering_write_scope')}
        financial_before = {name: tuple(tuple(row) for row in self.conn.execute('SELECT * FROM ' + name + ' ORDER BY rowid')) for name in ('household_charges', 'household_charge_lines', 'household_charge_provenance', 'household_payments', 'household_adjustments', 'household_skips', 'household_payment_reversals', 'household_adjustment_reversals', 'household_skip_reversals')}
        self.conn.close()
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.conn.close)
        self.assertEqual(financial_before, {name: tuple(tuple(row) for row in self.conn.execute('SELECT * FROM ' + name + ' ORDER BY rowid')) for name in financial_before})
        rebuild(self.conn)
        self.assertEqual(source_before, {name: tuple(tuple(row) for row in self.conn.execute('SELECT * FROM ' + name)) for name in source_before})
        streams = tuple(replace(stream, mode='existing', opening_values=(), baseline_confirmed=False, historical_episode=None) if stream.mode == 'new' else stream for stream in manifest.streams)
        manifest = replace(manifest, source_digest=inventory(self.conn).source_digest, streams=streams)
        prepared = preview(self.conn, manifest)
        self.assertEqual((), prepared.diagnostics)
        replay = apply(self.conn, manifest, prepared)
        self.assertTrue(replay.completed)
        for name, rows in financial_before.items():
            if name == 'household_charge_provenance':
                continue  # The envelope records the newly selected manifest.
            actual = tuple(tuple(row) for row in self.conn.execute('SELECT * FROM ' + name + ' ORDER BY rowid'))
            if name in ('household_payments', 'household_skips'):
                # Those source families have no creation timestamp; target timestamps are generated.
                rows = tuple(row[:-1] for row in rows)
                actual = tuple(row[:-1] for row in actual)
            self.assertEqual(rows, actual, name)
        self.assertEqual(source_before['metering_charge_provenance'], tuple(tuple(row) for row in self.conn.execute('SELECT * FROM metering_charge_provenance')))
        self.assertEqual([], self.conn.execute('PRAGMA foreign_key_check').fetchall())
        self.assertEqual('ok', self.conn.execute('PRAGMA integrity_check').fetchone()[0])
        self.conn.close()
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.conn.close)
        self.assertEqual(replay, apply(self.conn, manifest, prepared))
        self.assertEqual(2, self.conn.execute("SELECT count(*) FROM household_migration_keys WHERE source_table='tariff_components' AND target_table='household_plan_components' AND target_id LIKE ?", ('%' + original.plan_id + '%',)).fetchone()[0])
