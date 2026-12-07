"""Observable synthetic activation/save/correction and accidental-writer falsifiers."""
import sqlite3
import unittest
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from adapters.sqlite_metering import SQLiteMetering
from application.composition import build_desktop_workflow
from application.desktop_contract import ConflictError, ValidationError
from application.desktop_metering_workflow import DesktopMeteringWorkflow
from core.catalog import (
    ChargeKind,
)
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.metering_records import (
    ComponentBinding,
    Household,
    MeteringStorageError,
    ServiceBinding,
)
from core.period_workflow import (
    BilledUpdate,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.tariff_workflow import RateUpdate
from presentation.quick_report import build_quick_report


class ActivationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'synthetic.sqlite'
        db.init_db(database=self.path, now=datetime(2026, 8, 1))
        self.factory = db.connection_factory(self.path)
        self.now = date(2026, 9, 3)
        self.store = SQLiteMetering(self.factory)
        self.store.initialize()
        self.store.create_household(Household('h', 'Home'))
        self.operations = DesktopMeteringWorkflow(self.store, lambda: self.now)
        self.periods = SQLiteNormalizedPeriodWorkflow(self.factory, lambda: self.now)
        self.editor = SQLitePeriodEditor(self.factory, lambda: self.now)
        self.reader = NormalizedPeriodReader(self.factory)
        self.catalog = SQLiteUtilityCatalog(self.factory)
        self.configure('water')
        self.desktop = build_desktop_workflow(self.factory, clock=lambda: datetime.combine(self.now, datetime.min.time()))

    def details(self, period='2026-08', service='water'):
        detail = self.reader.get_utility_details(period, service)
        assert detail is not None
        return detail

    def provenance(self, period='2026-08', service='water'):
        provenance = self.details(period, service).episode_provenance
        assert provenance is not None
        return provenance

    def configure(self, key):
        choice = next(c for c in self.store.list_catalog_choices() if c.service_key == key)
        self.store.create_stream(MeasurementStream(key, 'h', tuple(MeasurementChannel(c.key, c.title, c.unit) for c in choice.channels)))
        self.store.save_service_binding(ServiceBinding('h', key, None, None, tuple(ComponentBinding(c.component_id, key, c.channel_key) for c in choice.components)), expected=None)

    def dump(self):
        with self.factory() as conn:
            return tuple(conn.iterdump())

    def execute(self, sql, args=()):
        with self.factory() as conn:
            conn.execute(sql, args)
            conn.commit()

    def adopt(self, present=True, values=None, service='water', confirmed=False):
        form = self.operations.prepare_adoption('h', service, present)
        return self.operations.commit_preparation(form, values if values is not None else ({'main':'1000'} if present else {}), confirmed)

    def operation(self, action, value, service='water'):
        form = self.operations.prepare_operation('h', service, action)
        return self.operations.commit_preparation(form, {'main':value})

    def save(self, values=None, period='2026-08', service='water'):
        context = self.editor.load(period).expected_metering_context
        return self.periods.save(period, (UtilityPeriodInput(service, tuple(NamedValue(key, Decimal(value)) for key,value in (values or {}).items())),), expected_metering_context=context)

    @staticmethod
    def form_values(form, readings):
        return {**{f.key: str(f.initial or 0) for g in form.groups for f in g.fields if ".quantity." in f.key}, **readings}

    def repeated(self):
        self.adopt()
        self.operation('remove', '1012')
        self.operation('install', '50')
        self.operation('remove', '57')
        self.operation('install', '1015')

    def test_observable_27_restart_correction_and_saved_history(self):
        # Deliberately no legacy baseline: all measurement authority comes from adoption.
        self.periods.save('2026-07', (UtilityPeriodInput('water', (NamedValue('main', Decimal('800')),)),))
        self.execute("DELETE FROM meter_readings WHERE period='2026-07'")
        with self.factory() as conn:
            old = tuple(tuple(row) for row in conn.execute("SELECT * FROM charges WHERE period='2026-07'"))
        self.repeated()
        form = self.desktop.period_form()
        result = self.desktop.submit_period(form.submission(self.form_values(form, {'water.reading.main':'1023'})))
        self.assertTrue(result.notice)
        detail = self.details()
        self.assertIsNotNone(detail)
        assert detail and detail.episode_provenance
        self.assertEqual(detail.episode_provenance.channel_quantities, (NamedValue('main', Decimal('27')),))
        self.assertEqual([r.value for r in detail.readings], [Decimal('1023')])
        self.assertIsNone(detail.readings[0].previous)
        self.assertEqual(len(detail.episode_provenance.episodes), 3)
        self.assertEqual(detail.active_channel_keys, ('main',))
        assert detail.calculated is not None
        self.assertGreater(detail.calculated, 0)
        self.assertEqual({line.quantity for line in detail.lines if line.kind is ChargeKind.METERED}, {Decimal('27')})
        self.assertIn('27', next(u.description for u in self.reader.get_utilities('2026-08') if u.key=='water'))
        self.assertIn('1023', str(build_quick_report(self.reader.get_period_details('2026-08'))))
        self.assertNotIn('Водоканал', str(self.reader.get_reminders(self.now)))
        self.assertTrue(self.desktop.dashboard())
        self.assertTrue(self.desktop.history())
        self.assertEqual(SQLiteAccountLedger(self.factory).get('water').periods[0].period, '2026-07')
        # Current live model changes; saved August remains the sole correction source.
        self.operation('remove', '1030')
        self.operation('install', '1')
        before = detail.episode_provenance
        tariffs = SQLiteNormalizedTariffWorkflow(self.factory, lambda: self.now)
        component = next(line.component_key for line in detail.lines if line.kind is ChargeKind.METERED)
        tariffs.apply((RateUpdate('water', component, '2026-08-01', Decimal('2')),), requested_recalculation_target='2026-08')
        updated = self.details()
        self.assertEqual(updated.episode_provenance, before)
        self.assertEqual({line.quantity for line in updated.lines if line.kind is ChargeKind.METERED}, {Decimal('27')})
        SQLiteMetering(self.factory).initialize()
        self.assertEqual(NormalizedPeriodReader(self.factory).get_utility_details('2026-08','water'), updated)
        with self.factory() as conn:
            self.assertEqual(tuple(tuple(row) for row in conn.execute("SELECT * FROM charges WHERE period='2026-07'")), old)
            self.assertFalse(conn.execute('SELECT * FROM metering_write_scope').fetchall())
            self.assertFalse(conn.execute("SELECT * FROM meter_readings WHERE period='2026-08'").fetchall())

    def test_absence_keeps_removed_quantities_and_stops_obsolete_prompts(self):
        self.adopt()
        self.operation('remove','1012')
        form = self.desktop.period_form()
        water = next(group for group in form.groups if group.service_key=='water')
        self.assertEqual(water.fields, ())
        self.assertNotIn('Вод', str(self.reader.get_reminders(self.now)))
        self.desktop.submit_period(form.submission(self.form_values(form, {})))
        details = self.details()
        self.assertEqual(details.readings, ())
        self.assertEqual(details.active_channel_keys, ())
        self.assertEqual(self.provenance(service=details.service_key).channel_quantities, (NamedValue('main',Decimal('12')),))
        self.assertNotIn('1012', str(build_quick_report(self.reader.get_period_details('2026-08'))))
        self.assertEqual(self.operations.prepare_operation('h','water','install').operation_month,'2026-09')

    def test_legacy_creation_skips_archived_owner_and_keeps_unrelated_service(self):
        from adapters.sqlite_households import SQLiteHouseholds

        self.adopt()
        retained = self.editor.load('2026-08')
        water = UtilityPeriodInput('water', (NamedValue('main', Decimal(1010)),))
        self.assertIn('water', {utility.service_key for utility in retained.utilities})
        before = self.store.load_stream('water')
        households = SQLiteHouseholds(self.factory)
        households.archive_household('h')
        with self.assertRaises(PeriodCalculationError):
            self.periods.save('2026-08', (water,), expected_metering_context=retained.expected_metering_context)
        fresh = self.editor.load('2026-08')
        self.assertNotIn('water', {utility.service_key for utility in fresh.utilities})
        with self.assertRaises(PeriodCalculationError):
            self.periods.save('2026-08', (water,), expected_metering_context=fresh.expected_metering_context)
        self.periods.save('2026-08', (UtilityPeriodInput('garbage'),), expected_metering_context=fresh.expected_metering_context)
        self.assertEqual(self.store.load_stream('water'), before)
        self.assertIsNone(self.reader.get_utility_details('2026-08', 'water'))
        self.assertIsNotNone(self.reader.get_utility_details('2026-08', 'garbage'))

    def test_absent_adoption_and_measured_zero_obligation(self):
        result = self.adopt(False)
        self.assertEqual(result.activation_facts[0][3], 'absent')
        self.assertEqual(result.snapshot.episodes, ())
        with self.assertRaises(ValidationError):
            self.operations.prepare_adoption('h','water',False)
        self.save()
        settlement = SQLiteAccountLedger(self.factory).get('water')
        self.assertEqual(settlement.periods[0].amount, Decimal('28.10'))
        self.assertEqual(self.provenance().submission_readings, ())
        self.operation('install','12')
        self.now = date(2026,10,3)
        self.save({'main':'12'}, '2026-09')
        settlement = SQLiteAccountLedger(self.factory).get('water')
        self.assertEqual(settlement.periods[-1].amount, Decimal('28.10'))

    def test_multichannel_partial_rejected_and_complete_zero(self):
        self.configure('electricity')
        self.adopt(True, {'day':'20','night':'50'}, 'electricity')
        before = self.dump()
        with self.assertRaises(PeriodCalculationError):
            self.save({'day':'20'}, service='electricity')
        self.assertEqual(self.dump(), before)
        self.save({'day':'20','night':'50'}, service='electricity')
        details = self.details(service='electricity')
        self.assertEqual({q.value for q in self.provenance(service=details.service_key).channel_quantities}, {Decimal('0')})
        self.assertEqual(SQLiteAccountLedger(self.factory).get('electricity').periods[0].amount,Decimal('0'))

    def test_stale_replay_clock_and_context_without_writes(self):
        form = self.operations.prepare_adoption('h','water',True)
        self.now = date(2026,10,1)
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.operations.commit_preparation(form,{'main':'1'})
        self.assertEqual(self.dump(), before)
        self.now = date(2026,9,3)
        self.operations.commit_preparation(form,{'main':'1'})
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.operations.commit_preparation(form,{'main':'1'})
        self.assertEqual(self.dump(), before)
        displayed = self.desktop.period_form()
        self.operation('remove','3')
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.desktop.submit_period(displayed.submission({'water.reading.main':'4'}))
        self.assertEqual(self.dump(),before)

    def test_observable_bypasses_block_but_financial_updates_work(self):
        self.adopt()
        stream = self.store.load_stream('water')
        episode = stream.episodes[0].episode_id
        before = self.dump()
        attempts = [
            lambda:self.store.install('water','x','2026-08',(ChannelValue('main',Decimal('1')),),expected_revision=stream.revision),
            lambda:self.store.remove('water',episode,'2026-08',(ChannelValue('main',Decimal('1001')),),expected_revision=stream.revision),
            lambda:self.store.save_monthly_reading('water',episode,MonthlyReading('2026-08',(ChannelValue('main',Decimal('1001')),)),expected_revision=stream.revision),
            lambda:self.periods.save('2026-08',(UtilityPeriodInput('water',(NamedValue('main',Decimal('1001')),)),)),
        ]
        for attempt in attempts:
            with self.assertRaises((ValueError, PeriodCalculationError)):
                attempt()
            self.assertEqual(self.dump(),before)
        binding = self.store.get_service_binding('h','water')
        assert binding is not None
        with self.assertRaises(MeteringStorageError):
            self.store.save_service_binding(replace(binding, components=()), expected=binding)
        definition = self.catalog.get('water')
        assert definition is not None
        with self.assertRaises(ValueError):
            self.catalog.save(replace(definition,active=False))
        with self.assertRaises(ValueError):
            self.catalog.save(replace(definition,channels=tuple(replace(c,unit='other') for c in definition.channels)))
        self.assertEqual(self.dump(),before)
        self.save({'main':'1001'})
        before = self.dump()
        with self.factory() as conn:
            channel = conn.execute("SELECT id FROM meter_channels WHERE service_key='water'").fetchone()[0]
            component = conn.execute("SELECT id FROM tariff_components WHERE service_key='water' LIMIT 1").fetchone()[0]
        for sql, args in [
            ("INSERT INTO meter_readings VALUES ('2026-08', ?, '9')",(channel,)),
            ("UPDATE charges SET calculated='9' WHERE service_key='water' AND period='2026-08'",()),
            ("DELETE FROM charges WHERE service_key='water' AND period='2026-08'",()),
            ("DELETE FROM charge_lines WHERE service_key='water' AND period='2026-08'",()),
            ("INSERT INTO charge_quantities VALUES ('2026-08', ?, '9')",(component,)),
        ]:
            with sqlite3.connect(self.path) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(sql,args)
            self.assertEqual(self.dump(),before)
        self.periods.record_billed('2026-08',(BilledUpdate('water',Decimal('50')),))
        SQLiteAccountLedger(self.factory).append_payment('2026-08','water','20','2026-09-03')
        self.assertEqual(self.details().billed,Decimal('50'))

    def test_late_operation_and_period_failures_restore_all_tables(self):
        before = self.dump()
        original = self.store._install
        def fail_install(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('late adoption')
        with patch.object(self.store,'_install',fail_install), self.assertRaises(RuntimeError):
            self.adopt()
        self.assertEqual(self.dump(), before)
        self.repeated()
        before = self.dump()
        original_lines = self.periods._write_charge_lines
        def fail_lines(*args):
            original_lines(*args)
            raise RuntimeError('late lines')
        with patch.object(self.periods,'_write_charge_lines',fail_lines), self.assertRaises(RuntimeError):
            self.save({'main':'1023'})
        self.assertEqual(self.dump(),before)
        with patch('adapters.normalized_workflow.encode_episode',side_effect=RuntimeError('late provenance')), self.assertRaises(RuntimeError):
            self.save({'main':'1023'})
        self.assertEqual(self.dump(),before)
        self.save({'main':'1023'})

    def test_cross_month_continuity_and_missing_historical_endpoint(self):
        self.adopt(values={'main':'50'})
        self.save({'main':'57'})
        self.now = date(2026,10,3)
        self.save({'main':'60'},'2026-09')
        self.assertEqual(self.provenance('2026-09').channel_quantities, (NamedValue('main',Decimal('3')),))
        self.now = date(2026,12,3)
        before = self.dump()
        with self.assertRaises(PeriodCalculationError):
            self.save({'main':'70'},'2026-11')
        self.assertEqual(self.dump(),before)

    def test_exact_prior_confirmation_and_manual_override(self):
        self.execute("INSERT INTO periods VALUES ('2026-07')")
        with self.factory() as conn:
            channel = conn.execute("SELECT id FROM meter_channels WHERE service_key='water'").fetchone()[0]
        self.execute("INSERT INTO meter_readings VALUES ('2026-07',?,'42')",(channel,))
        before = self.dump()
        with self.assertRaises(ValidationError):
            self.adopt(values={'main':'42'})
        self.assertEqual(self.dump(),before)
        result = self.adopt(values={'main':'44'})
        self.assertEqual(result.activation_facts[0][3],'manual')

    def test_corrupt_provenance_and_source_changes_fail_closed(self):
        self.adopt()
        self.save({'main':'1002'})
        self.execute("UPDATE metering_charge_provenance SET payload_version=99 WHERE service_key='water'")
        before = self.dump()
        with self.assertRaises(PeriodCalculationError):
            SQLiteNormalizedTariffWorkflow(self.factory,lambda:self.now).apply((RateUpdate('water','supply','2026-08-01',Decimal('2')),),requested_recalculation_target='2026-08')
        self.assertEqual(self.dump(),before)
        with self.assertRaises(PeriodCalculationError):
            self.details()

    def test_candidate_reuse_confirmation_and_source_matrix(self):
        cases = (
            (False, {'day': '42.0', 'night': '20'}, True, 'mixed_confirmed_legacy'),
            (True, {'day': '42', 'night': '20'}, True, 'mixed_confirmed_legacy'),
            (True, {'day': '43', 'night': '15'}, True, 'mixed_confirmed_legacy'),
            (True, {'day': '42', 'night': '15.0'}, True, 'confirmed_legacy'),
            (True, {'day': '43', 'night': '20'}, False, 'manual'),
            (True, {'day': '43', 'night': '20'}, True, 'manual'),
        )
        for complete, values, confirmed, source in cases:
            with self.subTest(complete=complete, values=values, confirmed=confirmed):
                # Each case uses an independent synthetic database and stream revision.
                fixture = ActivationTests()
                fixture.setUp()
                try:
                    fixture.configure('electricity')
                    fixture.execute("INSERT INTO periods VALUES ('2026-07')")
                    with fixture.factory() as conn:
                        channels = dict(conn.execute("SELECT key, id FROM meter_channels WHERE service_key='electricity'"))
                    fixture.execute("INSERT INTO meter_readings VALUES ('2026-07', ?, '42')", (channels['day'],))
                    if complete:
                        fixture.execute("INSERT INTO meter_readings VALUES ('2026-07', ?, '15')", (channels['night'],))
                    form = fixture.operations.prepare_adoption('h', 'electricity', True)
                    before = fixture.dump()
                    if source != 'manual':
                        with self.assertRaises(ValidationError):
                            fixture.operations.commit_preparation(form, values)
                        self.assertEqual(fixture.dump(), before)
                    result = fixture.operations.commit_preparation(form, values, confirmed)
                    self.assertEqual(result.activation_facts[0][3], source)
                    self.assertEqual(dict((v.channel_id, v.value) for v in result.snapshot.episodes[0].opening_values),
                                     {key: Decimal(value) for key, value in values.items()})
                finally:
                    fixture.doCleanups()

    def test_confirmed_baseline_and_exclusive_household_ownership(self):
        self.store.create_household(Household('other', 'Other'))
        self.store.create_stream(MeasurementStream('other-water', 'other', (MeasurementChannel('other-channel', 'main', 'м³'),)))
        binding = self.store.get_service_binding('h', 'water')
        assert binding is not None
        other = ServiceBinding('other', 'water', None, None, tuple(replace(c, stream_id='other-water', channel_id='other-channel') for c in binding.components))
        self.store.save_service_binding(other, expected=None)
        competing = self.operations.prepare_adoption('other', 'other-water', True)
        self.execute("INSERT INTO periods VALUES ('2026-07')")
        with self.factory() as conn:
            identity = conn.execute("SELECT id FROM meter_channels WHERE service_key='water'").fetchone()[0]
        self.execute("INSERT INTO meter_readings VALUES ('2026-07',?,'42')", (identity,))
        result = self.adopt(values={'main':'42'}, confirmed=True)
        self.assertEqual(result.activation_facts[0][3], 'confirmed_legacy')
        before = self.dump()
        with self.assertRaises((ConflictError, ValidationError)):
            self.operations.commit_preparation(competing, {'other-channel':'42'})
        self.assertEqual(self.dump(), before)

    def test_ordinary_sql_scope_is_transaction_local_to_serialized_writer(self):
        from adapters.sqlite_metering import authorized_write
        self.adopt()
        self.save({'main':'1001'})
        before = self.dump()
        with self.factory() as conn:
            conn.execute('BEGIN IMMEDIATE')
            with authorized_write(conn, '2026-08', ('water',), 'provenance_correction'):
                with sqlite3.connect(self.path, timeout=0) as other:
                    self.assertEqual(other.execute('SELECT * FROM metering_write_scope').fetchall(), [])
                    with self.assertRaises(sqlite3.OperationalError):
                        other.execute("UPDATE charges SET calculated='9' WHERE service_key='water' AND period='2026-08'")
                conn.execute("UPDATE charges SET calculated='9' WHERE service_key='water' AND period='2026-08'")
            conn.rollback()
        self.assertEqual(self.dump(), before)
        with self.factory() as conn:
            conn.execute('BEGIN IMMEDIATE')
            with authorized_write(conn, '2026-08', ('water',), 'provenance_correction'):
                conn.execute("UPDATE charges SET calculated=calculated WHERE service_key='water' AND period='2026-08'")
            conn.commit()
        self.assertEqual(self.dump(), before)
        abandoned = sqlite3.connect(self.path)
        abandoned.execute('BEGIN IMMEDIATE')
        abandoned.execute("INSERT INTO metering_write_scope VALUES ('water','2026-08','episode_save')")
        abandoned.close()
        self.assertEqual(self.dump(), before)

    def test_v1_upgrade_preserves_history_and_repeated_initialize(self):
        from db_metering import _TABLES
        path = self.path.with_name('version-one.sqlite')
        db.init_db(database=path, now=datetime(2026, 8, 1))
        factory = db.connection_factory(path)
        with factory() as conn:
            for name, definition in _TABLES.items():
                conn.execute(f'CREATE TABLE metering_{name} ({definition})')
            conn.execute('CREATE UNIQUE INDEX metering_one_open_episode ON metering_episodes(stream_id) WHERE closing_month IS NULL')
            conn.execute('INSERT INTO metering_schema_versions VALUES (1)')
            conn.execute("INSERT INTO metering_households VALUES ('v1','Existing',NULL)")
            conn.execute("INSERT INTO metering_streams VALUES ('v1','v1',1)")
            conn.execute("INSERT INTO metering_channels VALUES ('v1','main','main','m3',0)")
            conn.execute("INSERT INTO metering_episodes VALUES ('e','v1','2026-07',0,NULL,NULL)")
            conn.execute("INSERT INTO metering_episode_values VALUES ('e','v1','opening','2026-07','main','10')")
            conn.commit()
        old = SQLiteMetering(factory).load_stream('v1')
        SQLiteMetering(factory).initialize()
        self.assertEqual(SQLiteMetering(factory).load_stream('v1'), old)
        with factory() as conn:
            first = tuple(conn.iterdump())
        SQLiteMetering(factory).initialize()
        with factory() as conn:
            self.assertEqual(tuple(conn.iterdump()), first)
            self.assertEqual(conn.execute('SELECT version FROM metering_schema_versions').fetchone()[0], 2)

    def test_alias_identity_fixed_once_and_ordinary_quantity_correction(self):
        from core.catalog import (
            ChargeKind,
            MeterChannelDefinition,
            TariffComponentDefinition,
            TariffRateDefinition,
            UtilityDefinition,
        )
        from core.services import BillingMode
        rate = (TariffRateDefinition('2026-01-01', Decimal('2')),)
        self.catalog.save(UtilityDefinition('sample', 'Sample', BillingMode.METERED,
            channels=(MeterChannelDefinition('alias', 'Alias', 'm3'),),
            components=(TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, channel_key='alias', rates=rate),
                        TariffComponentDefinition('drain', 'Drain', ChargeKind.METERED, channel_key='alias', rates=rate),
                        TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED, rates=rate),
                        TariffComponentDefinition('area', 'Area', ChargeKind.QUANTITY, rates=rate))))
        self.store.create_stream(MeasurementStream('source', 'h', (MeasurementChannel('actual-channel', 'alias', 'm3'),)))
        with self.factory() as conn:
            ids = [row[0] for row in conn.execute("SELECT id FROM tariff_components WHERE service_key='sample' AND charge_kind='metered'")]
        self.store.save_service_binding(ServiceBinding('h','sample',None,None,tuple(ComponentBinding(i,'source','actual-channel') for i in ids)), expected=None)
        form = self.operations.prepare_adoption('h','source',True)
        self.operations.commit_preparation(form, {'actual-channel':'10'})
        context = self.editor.load('2026-08').expected_metering_context
        self.periods.save('2026-08', (UtilityPeriodInput('sample',(NamedValue('alias',Decimal('37')),),(NamedValue('area',Decimal('3')),)),), expected_metering_context=context)
        detail = self.reader.get_utility_details('2026-08','sample')
        assert detail and detail.episode_provenance
        self.assertEqual(detail.calculated, Decimal('116'))  # 27*2 + 27*2 + 2 + 3*2
        self.assertEqual(detail.readings[0].channel_key, 'alias')
        self.assertEqual(detail.readings[0].value, Decimal('37'))
        self.assertEqual(detail.episode_provenance.stream.channels[0].channel_id, 'actual-channel')
        self.assertEqual(next(u for u in self.editor.load('2026-08').utilities if u.service_key=='sample').readings[0].value, Decimal('37'))
        SQLiteNormalizedTariffWorkflow(self.factory,lambda:self.now).apply((RateUpdate('sample','supply','2026-08-01',Decimal('3')),),requested_recalculation_target='2026-08')
        updated = self.reader.get_utility_details('2026-08','sample')
        assert updated is not None
        self.assertEqual(updated.calculated, Decimal('143'))
        self.assertEqual(updated.episode_provenance, detail.episode_provenance)

    def test_public_atomic_callback_runs_once_under_write_lock_with_one_clock_sample(self):
        from unittest.mock import Mock

        from application.metering_storage import PreparedMeterOperation
        from core.metering_records import PreparationFacts

        clock = Mock(return_value=self.now)
        calls = []

        def decide(facts):
            self.assertIsInstance(facts, PreparationFacts)
            calls.append(facts)
            # A second connection cannot acquire a write transaction while policy runs.
            with self.factory() as other:
                other.execute('PRAGMA busy_timeout = 0')
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute('BEGIN IMMEDIATE')
            return PreparedMeterOperation('adoption', False, '2026-08', (), 'absent', None)

        result = self.store.commit_preparation('h', 'water', clock, decide)
        self.assertEqual(len(calls), 1)
        self.assertEqual(clock.call_count, 1)
        self.assertEqual(result.snapshot.revision, 1)
        self.assertEqual(self.store.list_activations('h'), (('water', '2026-08', 'absent'),))

    def test_public_atomic_callback_failure_and_partial_write_failure_roll_back(self):
        from application.metering_storage import PreparedMeterOperation

        before = self.dump()

        def reject(_facts):
            raise ValidationError('callback rejected')

        with self.assertRaisesRegex(ValidationError, 'callback rejected'):
            self.store.commit_preparation('h', 'water', lambda: self.now, reject)
        self.assertEqual(self.dump(), before)
        command = PreparedMeterOperation('adoption', True, '2026-08',
                                         (ChannelValue('main', Decimal('0')),), 'manual', 'new')
        original = self.store._install

        def fail_after_install(*args):
            original(*args)
            raise RuntimeError('after episode write')

        with patch.object(self.store, '_install', side_effect=fail_after_install):
            with self.assertRaisesRegex(RuntimeError, 'after episode write'):
                self.store.commit_preparation('h', 'water', lambda: self.now, lambda _: command)
        self.assertEqual(self.dump(), before)

    def test_public_atomic_result_collection_failure_rolls_back(self):
        from application.metering_storage import PreparedMeterOperation
        command = PreparedMeterOperation('adoption', False, '2026-08', (), 'absent', None)
        before = self.dump()
        original = self.store._activation_facts
        calls = 0

        def collect(conn, stream):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError('result collection failed')
            return original(conn, stream)

        with patch.object(self.store, '_activation_facts', side_effect=collect):
            with self.assertRaisesRegex(RuntimeError, 'result collection failed'):
                self.store.commit_preparation('h', 'water', lambda: self.now, lambda _: command)
        self.assertEqual(self.dump(), before)

    def test_public_atomic_rejects_invalid_command_shapes_without_writes(self):
        from application.metering_storage import PreparedMeterOperation
        valid = PreparedMeterOperation('adoption', False, '2026-08', (), 'absent', None)
        invalid = (
            replace(valid, action='unknown'), replace(valid, meter_present=None),
            replace(valid, baseline_source='manual'), replace(valid, baseline_source=None),
            replace(valid, new_episode_id='unexpected'), replace(valid, operation_month='2026-99'),
            replace(valid, values=(ChannelValue('main', Decimal('0')),)),
            replace(valid, meter_present=True, baseline_source='manual'),
            replace(valid, action='install', meter_present=None, baseline_source='manual', new_episode_id='e'),
            replace(valid, action='remove', meter_present=None, baseline_source=None, new_episode_id='e'),
        )
        for command in invalid:
            with self.subTest(command=command):
                before = self.dump()
                with self.assertRaises(MeteringStorageError):
                    self.store.commit_preparation('h', 'water', lambda: self.now, lambda _: command)
                self.assertEqual(self.dump(), before)
