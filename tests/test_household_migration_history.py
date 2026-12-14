"""Frozen imported projections, ledger eligibility, correction and archive guards."""
import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import db_households
from adapters.household_ledger import HouseholdLedger
from adapters.household_migration_history import (
    decode_imported_history,
    encode_imported_history,
    imported_calculation,
    imported_details,
)
from adapters.household_periods import HouseholdPeriodReader
from adapters.sqlite_households.saved_state import charge_write_scope
from application.desktop.read_workflow import DesktopReadWorkflow
from application.household_storage import HouseholdBillDetails
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.households import HouseholdContext, HouseholdError
from core.period_workflow import (
    CalculationDetailsStatus,
    MeterReadingSnapshot,
    NamedValue,
    UtilityBillDetails,
    UtilityPeriodInput,
)
from core.services import BillingMode
from presentation.quick_report import build_quick_report
from tests.test_household_periods import HouseholdFixture


class MigrationHistoryTests(HouseholdFixture):
    def payload(self, calculated: Decimal | None = Decimal(0), status=CalculationDetailsStatus.UNAVAILABLE_LEGACY, previous=None):
        details = UtilityBillDetails('2026-01', 'source-water', 'Old water', 'payment text', BillingMode.METERED,
            (MeterReadingSnapshot('old-main', 'Unused old title', 'm3', Decimal(120), previous),), (), status,
            calculated, Decimal(9), ('old-main', 'inactive-channel'), 'source-account', 'submission text', 'submission-key')
        definition = UtilityDefinition('target', 'Water', BillingMode.METERED, channels=(MeterChannelDefinition('main', 'Main', 'm3'),),
            components=(TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, 'm3', 'main', (TariffRateDefinition('2026-01-01', Decimal(1)),)),))
        return encode_imported_history(details, definition, UtilityPeriodInput('target', readings=(NamedValue('main', Decimal(120)),)),
            previous_readings=() if previous is None else (NamedValue('main', previous),), raw_source={'source_kind': 'legacy', 'source_payload': None}, calculated_eligible=previous is not None)

    def test_imported_details_preserve_literal_source_account_roles(self):
        self.save(self.a, '2026-01')
        charge = self.periods.read(self.a, '2026-01').charges[0]
        settlement = HouseholdLedger(self.store, self.a).get(charge.account_id)
        definition = UtilityDefinition('target', 'Water', BillingMode.METERED)

        def account_text(detail):
            period = SimpleNamespace(period='2026-01', utilities=(detail,),
                calculated_total=Decimal(0), billed_total=Decimal(9))
            reader = SimpleNamespace(get_period_details=lambda month: period)
            ledger = SimpleNamespace(get=lambda key: settlement)
            workflow = DesktopReadWorkflow(
                reader, ledger, None, None, HouseholdContext('household', self.a, 1),
                quick_report_builder=build_quick_report,
            )
            return workflow.details('2026-01').utilities[0].account_text

        cases = (
            ('shared', 'source-account', 'PAY', 'READ', False, 'Особовий рахунок: PAY'),
            ('separate', 'submission', 'PAY', 'READ', False,
                'Платіжний особовий рахунок: PAY\nОсобовий рахунок подання показників: READ'),
            ('separate equal numbers', 'submission', 'SAME', 'SAME', False,
                'Платіжний особовий рахунок: SAME\nОсобовий рахунок подання показників: SAME'),
            ('empty reading key', '', 'PAY', '', False, 'Особовий рахунок: PAY'),
            ('empty numbers', 'source-account', '', '', False, None),
            ('separate empty numbers', 'submission', '', '', False,
                'Особовий рахунок подання показників не вказаний'),
            ('explicit shared', 'source-account', 'PAY', 'READ', True,
                'Платіжний особовий рахунок: PAY\nОсобовий рахунок подання показників: READ'),
            ('explicit empty key', '', 'PAY', '', True,
                'Платіжний особовий рахунок: PAY\nОсобовий рахунок подання показників не вказаний'),
        )
        for name, reading_key, payment, submission, explicit, expected in cases:
            with self.subTest(name=name):
                source_type = HouseholdBillDetails if explicit else UtilityBillDetails
                source = source_type(period='2026-01', service_key='source', title='Water',
                    account_number=payment, billing_mode=BillingMode.METERED, readings=(), lines=(),
                    calculation_details=CalculationDetailsStatus.UNAVAILABLE_LEGACY,
                    calculated=Decimal(0), billed=Decimal(9), account_key='source-account',
                    reading_account_key=reading_key, reading_account_number=submission)
                raw = encode_imported_history(source, definition, UtilityPeriodInput('target'),
                    raw_source={}, calculated_eligible=False)
                imported = imported_details(replace(charge, provenance=raw,
                    payment_account_text=payment, submission_account_text=submission))
                self.assertNotEqual(source.account_key, imported.account_key)
                self.assertEqual(charge.account_id, imported.account_key)
                self.assertEqual(expected, account_text(source))
                self.assertEqual(expected, account_text(imported))
                native = HouseholdBillDetails(period=source.period, service_key=source.service_key,
                    title=source.title, account_number=payment, billing_mode=source.billing_mode,
                    readings=(), lines=(), calculation_details=source.calculation_details,
                    calculated=source.calculated, billed=source.billed, account_key=source.account_key,
                    reading_account_key=reading_key, reading_account_number=submission,
                    submission_account_explicit=explicit)
                self.assertIsNone(native.quick_report_context)
                self.assertEqual(expected, account_text(native))

    def test_projection_preserves_saved_detail_dimensions_and_live_money(self):
        self.save(self.a, '2026-01')
        charge = self.periods.read(self.a, '2026-01').charges[0]
        for calculated, billed, status, previous in ((None, None, CalculationDetailsStatus.UNAVAILABLE_LEGACY, None),
                (Decimal(0), Decimal(9), CalculationDetailsStatus.SNAPSHOT, Decimal(120)),
                (Decimal(12), None, CalculationDetailsStatus.NOT_APPLICABLE, Decimal(100))):
            imported = replace(charge, calculated=calculated, billed=billed, provenance=self.payload(calculated, status, previous))
            detail = HouseholdPeriodReader._details(imported)
            self.assertEqual((calculated, billed, status), (detail.calculated, detail.billed, detail.calculation_details))
            self.assertEqual(('old-main', 'inactive-channel'), detail.active_channel_keys)
            self.assertEqual(previous, detail.readings[0].previous)
            self.assertEqual('Unused old title', detail.readings[0].title)
            self.assertEqual('submission-key', detail.reading_account_key)
            self.assertEqual(charge.service_id, detail.service_key)

    def test_real_episode_payload_retains_submission_and_contributions(self):
        from core.metering import (
            ChannelValue,
            MeasurementChannel,
            MeasurementStream,
            MeterBoundary,
            MeterEpisode,
            MonthlyReading,
        )
        from core.period_workflow import EpisodeChargeProvenance

        def value(n):
            return (ChannelValue('main', Decimal(n)),)
        stream = MeasurementStream('real', 'source-household', (MeasurementChannel('main', 'main', 'm3'),))
        episodes = (
            MeterEpisode('old', 'real', MeterBoundary('2026-01', 0), value(100), MeterBoundary('2026-01', 1), value(105)),
            MeterEpisode('new', 'real', MeterBoundary('2026-01', 2), value(0), readings=(MonthlyReading('2026-01', value(7)),)),
        )
        provenance = EpisodeChargeProvenance('source-household', stream, episodes, '2026-01', 1,
            ((1, 'supply', 'metered', 1, 'main'),), ((1, 'main', 'Main', 'm3', 'main'),),
            (NamedValue('main', Decimal(12)),), (NamedValue('supply', Decimal(12)),), 'new',
            (MeterReadingSnapshot('main', 'Main', 'm3', Decimal(7)),))
        details = UtilityBillDetails('2026-01', 'source', 'Water', '', BillingMode.METERED, provenance.submission_readings,
            (), CalculationDetailsStatus.SNAPSHOT, Decimal(12), None, ('main',), episode_provenance=provenance)
        definition = UtilityDefinition('target', 'Water', BillingMode.METERED,
            components=(TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, 'm3', 'main'),))
        raw = encode_imported_history(details, definition, UtilityPeriodInput('target'), metered_quantities=provenance.metered_quantities,
            raw_source={'source_kind': 'episodes', 'payload_version': 1}, calculated_eligible=True)
        self.save(self.a, '2026-01')
        charge = replace(self.periods.read(self.a, '2026-01').charges[0], provenance=raw)
        projected = HouseholdPeriodReader._details(charge)
        self.assertEqual(provenance, projected.episode_provenance)
        self.assertEqual(Decimal(7), projected.readings[0].value)
        self.assertIsNone(projected.readings[0].previous)

    def test_quick_report_context_is_frozen_and_strictly_decoded(self):
        from application.household_storage import QuickReportContext
        self.save(self.a,'2026-01')
        charge=replace(self.periods.read(self.a,'2026-01').charges[0],provenance=self.payload())
        detail=HouseholdPeriodReader._details(charge)
        self.assertEqual(QuickReportContext('source-water','','source-account',False),detail.quick_report_context)
        for change in ('missing','extra','integer-bool','wrong-text'):
            payload=json.loads(self.payload())
            context=payload['detail']['quick_report_context']
            if change=='missing':
                del payload['detail']['quick_report_context']
            elif change=='extra':
                context['unknown']='x'
            elif change=='integer-bool':
                context['submission_account_explicit']=1
            else:
                context['account_key']=None
            with self.assertRaises(HouseholdError):
                decode_imported_history(json.dumps(payload),'2026-01')

    def test_malformed_and_unknown_imports_fail_closed(self):
        valid = json.loads(self.payload())
        for key, value in (('version', 2), ('source_kind', 'unknown'), ('calculated_eligible', 1), ('detail', {})):
            bad = dict(valid, **{key: value})
            with self.assertRaises(HouseholdError):
                decode_imported_history(json.dumps(bad), '2026-01')
        bad = json.loads(self.payload())
        bad['detail']['readings'][0]['value'] = 'NaN'
        with self.assertRaises(HouseholdError):
            decode_imported_history(json.dumps(bad), '2026-01')

    def test_imported_correction_uses_prior_saved_endpoint_and_split_rates(self):
        raw = self.payload(previous=Decimal(100))
        proposed = SimpleNamespace(components=(TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, 'm3', 'main',
            (TariffRateDefinition('2026-01-01', Decimal(1)), TariffRateDefinition('2026-01-17', Decimal(3)))),))
        calculation, payload = imported_calculation({'month': '2026-01', 'service_id': 'target', 'title': 'Water'}, proposed, raw)
        self.assertEqual(Decimal('39.35'), calculation.total)
        self.assertEqual(2, len(calculation.lines))
        self.assertEqual(json.loads(raw), payload)

    def test_saved_ordinary_quantity_and_billed_only_correction_contract(self):
        details = UtilityBillDetails('2026-01', 'source', 'Ordinary', '', BillingMode.FIXED, (), (),
            CalculationDetailsStatus.SNAPSHOT, Decimal(8), None)
        component = TariffComponentDefinition('people', 'People', ChargeKind.QUANTITY, 'people', rates=(TariffRateDefinition('2026-01-01', Decimal(2)),))
        definition = UtilityDefinition('target', 'Ordinary', BillingMode.FIXED, components=(component,))
        raw = encode_imported_history(details, definition, UtilityPeriodInput('target', quantities=(NamedValue('people', Decimal(4)),)),
            raw_source={}, calculated_eligible=True)
        proposed = SimpleNamespace(components=(replace(component, rates=(TariffRateDefinition('2026-01-01', Decimal(3)),)),))
        result, _ = imported_calculation({'month': '2026-01', 'service_id': 'target', 'title': 'Ordinary'}, proposed, raw)
        self.assertEqual(Decimal(12), result.total)
        billed = encode_imported_history(replace(details, billing_mode=BillingMode.BILLED_ONLY),
            replace(definition, billing_mode=BillingMode.BILLED_ONLY), UtilityPeriodInput('target'), raw_source={}, calculated_eligible=True)
        with self.assertRaisesRegex(HouseholdError, 'no calculation'):
            imported_calculation({'month': '2026-01', 'service_id': 'target', 'title': 'Ordinary'}, proposed, billed)

    def test_initial_zero_eligibility_changes_settlement_without_mutating_charge(self):
        self.save(self.a, '2026-01')
        service = self.services[self.a].service_id
        identity = (self.a, '2026-01', service)
        with self.store.transaction(write=True) as conn:
            with charge_write_scope(conn, 'correction', (identity,)):
                conn.execute('UPDATE household_charges SET calculated=?,billed=? WHERE household_id=? AND month=? AND service_id=?', ('0', '9', *identity))
            conn.execute("INSERT INTO household_migration_runs VALUES ('r','s','m','2026-02',1,'{}',0)")
            conn.execute('INSERT INTO household_migration_charge_facts VALUES (?,?,?,?,?)', ('r', *identity, 0))
        result = HouseholdLedger(self.store, self.a).get(self.accounts[self.a].account_id)
        self.assertEqual(Decimal(9), result.periods[0].amount)
        self.assertEqual(Decimal(0), self.periods.read(self.a, '2026-01').charges[0].calculated)
        self.save(self.b, '2026-01')
        other = (self.b, '2026-01', self.services[self.b].service_id)
        with self.store.transaction(write=True) as conn:
            with charge_write_scope(conn, 'correction', (other,)):
                conn.execute('UPDATE household_charges SET calculated=?,billed=? WHERE household_id=? AND month=? AND service_id=?', ('0', '9', *other))
            conn.execute('INSERT INTO household_migration_charge_facts VALUES (?,?,?,?,?)', ('r', *other, 1))
        settled = HouseholdLedger(self.store, self.b).get(self.accounts[self.b].account_id)
        self.assertEqual(Decimal(0), settled.periods[0].amount)


    def test_runs_accept_only_supported_versions_and_period_mapping_fans_out(self):
        import sqlite3
        for version in (1, 2, 3):
            with self.store.transaction(write=True) as conn:
                conn.execute('INSERT INTO household_migration_runs VALUES (?,?,?,?,?,?,0)', (f'v{version}', 's', 'm', '2026-02', version, '{}'))
        for version in (0, 4):
            with self.assertRaises(HouseholdError):
                with self.store.transaction(write=True) as conn:
                    conn.execute('INSERT INTO household_migration_runs VALUES (?,?,?,?,?,?,0)', (f'v{version}', 's', 'm', '2026-02', version, '{}'))
        with self.store.transaction(write=True) as conn:
            conn.execute("INSERT INTO household_migration_keys VALUES ('v2','periods','source','household_periods','a')")
            conn.execute("INSERT INTO household_migration_keys VALUES ('v2','periods','source','household_periods','b')")
        self.assertEqual(2, self.conn.execute('SELECT count(*) FROM household_migration_keys').fetchone()[0])
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO household_migration_keys VALUES ('v1','periods','other','household_periods','a')")
        self.conn.rollback()

    def test_completed_archive_freezes_source_and_metadata_and_cutover(self):
        self.save(self.a, '2026-01')
        with self.store.transaction(write=True) as conn:
            conn.execute("INSERT INTO household_migration_runs VALUES ('r','s','m','2026-02',1,'{}',0)")
            conn.execute('INSERT INTO household_migration_charge_facts VALUES (?,?,?,?,?)', ('r', self.a, '2026-01', self.services[self.a].service_id, 1))
            conn.execute('INSERT INTO household_migration_households VALUES (?,?,?)', ('r', self.a, '2026-02'))
            conn.execute('INSERT INTO household_migration_households VALUES (?,?,?)', ('r', self.b, '2026-02'))
            conn.execute("UPDATE household_migration_runs SET completed=1 WHERE migration_id='r'")
        for sql in ("UPDATE household_migration_runs SET source_digest='changed'", "DELETE FROM household_migration_runs", "INSERT INTO readings VALUES ('2026-02')"):
            with self.assertRaises(HouseholdError):
                with self.store.transaction(write=True) as conn:
                    conn.execute(sql)
        with self.assertRaisesRegex(HouseholdError, 'cutover'):
            self.periods.editor(self.a, '2026-01')
        with self.assertRaisesRegex(HouseholdError, 'cutover'):
            self.periods.editor(self.b, '2026-01')
        db_households.initialize(self.conn)
        self.assertEqual(1, self.conn.execute('SELECT completed FROM household_migration_runs').fetchone()[0])
