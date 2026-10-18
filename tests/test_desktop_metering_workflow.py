"""Synthetic automatic-month preparation and full-context freshness checks."""
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from adapters.sqlite_metering import SQLiteMetering
from application.desktop_contract import ConflictError, ValidationError
from application.desktop_metering_workflow import DesktopMeteringWorkflow
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.metering_records import ComponentBinding, Household, ServiceBinding


class MeterPreparationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'synthetic.sqlite'
        db.init_db(database=self.path, now=datetime(2026, 8, 1))
        self.factory = db.connection_factory(self.path)
        self.store = SQLiteMetering(self.factory)
        self.store.initialize()
        self.store.create_household(Household('h', 'Home'))
        self.now = date(2026, 9, 3)
        self.workflow = DesktopMeteringWorkflow(self.store, lambda: self.now)
        self.configure('water')

    def configure(self, service):
        choice = next(c for c in self.store.list_catalog_choices() if c.service_key == service)
        self.store.create_stream(MeasurementStream(service, 'h', tuple(MeasurementChannel(c.key, c.title, c.unit) for c in choice.channels)))
        self.store.save_service_binding(ServiceBinding('h', service, None, None, tuple(ComponentBinding(c.component_id, service, c.channel_key) for c in choice.components)), expected=None)

    def dump(self):
        with self.factory() as conn:
            return tuple(conn.iterdump())

    def execute(self, sql, args=()):
        with self.factory() as conn:
            conn.execute(sql, args)
            conn.commit()

    def opening(self):
        return (ChannelValue('main', Decimal('0')),)

    def install(self):
        self.store.install('water', 'e', '2026-07', self.opening(), expected_revision=0)

    def test_adoption_manual_and_restart_read_only(self):
        before = self.dump()
        form = self.workflow.prepare_adoption('h', 'water', True)
        self.assertEqual(form.operation_month, '2026-08')
        self.assertIsNotNone(form.warning)
        self.assertEqual(form.baseline_candidates, ())
        self.assertEqual(form.baseline_source_month, '2026-07')
        result = self.workflow.validate_preparation(form, {'main': '12,5'})
        self.assertEqual(result.values, (ChannelValue('main', Decimal('12.5')),))
        self.assertEqual(DesktopMeteringWorkflow(SQLiteMetering(self.factory), lambda: self.now).prepare_adoption('h', 'water', True), form)
        self.assertEqual(self.dump(), before)
        no_meter = self.workflow.prepare_adoption('h', 'water', False)
        self.assertEqual(no_meter.fields, ())
        self.workflow.validate_preparation(no_meter, {})
        with self.assertRaises(ValidationError):
            self.workflow.validate_preparation(no_meter, {'main': '0'})

    def test_exact_baseline_confirmation_and_older_not_substituted(self):
        with self.factory() as conn:
            identity = conn.execute("SELECT id FROM meter_channels WHERE service_key = 'water'").fetchone()[0]
        self.execute("INSERT OR IGNORE INTO periods VALUES ('2026-07')")
        self.execute('INSERT INTO meter_readings VALUES (?, ?, ?)', ('2026-07', identity, '42'))
        form = self.workflow.prepare_adoption('h', 'water', True)
        self.assertEqual(form.baseline_candidates, (ChannelValue('main', Decimal('42')),))
        with self.assertRaises(ValidationError):
            self.workflow.validate_preparation(form, {'main': '42'})
        self.workflow.validate_preparation(form, {'main': '42'}, True)
        self.execute("UPDATE meter_readings SET value = '43' WHERE channel_id = ? AND period = '2026-07'", (identity,))
        with self.assertRaises(ConflictError):
            self.workflow.validate_preparation(form, {'main': '42'}, True)
        self.now = date(2026, 10, 1)
        self.assertEqual(self.workflow.prepare_adoption('h', 'water', True).baseline_candidates, ())

    def test_each_reused_candidate_requires_confirmation(self):
        self.configure('electricity')
        self.execute("INSERT INTO periods VALUES ('2026-07')")
        with self.factory() as conn:
            channels = dict(conn.execute("SELECT key, id FROM meter_channels WHERE service_key='electricity'"))
        self.execute("INSERT INTO meter_readings VALUES ('2026-07', ?, '42')", (channels['day'],))
        for complete in (False, True):
            if complete:
                self.execute("INSERT INTO meter_readings VALUES ('2026-07', ?, '15')", (channels['night'],))
            form = self.workflow.prepare_adoption('h', 'electricity', True)
            before = self.dump()
            for values in ({'day': '42.0', 'night': '20'}, {'day': '42', 'night': '15'}):
                with self.subTest(complete=complete, values=values):
                    with self.assertRaises(ValidationError):
                        self.workflow.validate_preparation(form, values)
                    self.workflow.validate_preparation(form, values, True)
            for confirmed in (False, True):
                self.workflow.validate_preparation(form, {'day': '43', 'night': '20'}, confirmed)
            self.assertEqual(self.dump(), before)

    def test_zero_and_incomplete_readings_close_previous_month(self):
        self.install()
        form = self.workflow.prepare_operation('h', 'water', 'remove')
        self.assertEqual(form.operation_month, '2026-08')
        self.store.save_monthly_reading('water', 'e', MonthlyReading('2026-08', self.opening()), expected_revision=1)
        fresh = self.workflow.prepare_operation('h', 'water', 'remove')
        self.assertEqual((fresh.operation_month, fresh.warning), ('2026-09', None))
        with self.assertRaises(ConflictError):
            self.workflow.validate_preparation(form, {'main': '0'})
        self.configure('electricity')
        self.store.install('electricity', 'electric', '2026-07', (ChannelValue('day', Decimal('0')), ChannelValue('night', Decimal('0'))), expected_revision=0)
        self.store.save_monthly_reading('electricity', 'electric', MonthlyReading('2026-08', (ChannelValue('day', Decimal('0')),)), expected_revision=1)
        self.assertEqual(self.workflow.prepare_operation('h', 'electricity', 'remove').operation_month, '2026-09')

    def test_immutable_period_omitted_readings_and_january(self):
        self.execute("INSERT INTO periods VALUES ('2026-08')")
        self.assertEqual(self.workflow.prepare_adoption('h', 'water', True).operation_month, '2026-09')
        self.now = date(2027, 1, 1)
        self.assertEqual(self.workflow.prepare_adoption('h', 'water', True).operation_month, '2026-12')

    def test_payment_facts_and_reversal_freshness(self):
        # Payments necessarily reference a saved period: Q2 takes precedence.
        self.execute("INSERT INTO periods VALUES ('2026-08')")
        form = self.workflow.prepare_adoption('h', 'water', False)
        self.execute("INSERT INTO account_payments(account_key, period, amount) VALUES ('water', '2026-08', '10')")
        with self.assertRaises(ConflictError):
            self.workflow.validate_preparation(form, {})
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.workflow.commit_preparation(form, {})
        self.assertEqual(self.dump(), before)
        paid = self.workflow.prepare_adoption('h', 'water', False)
        self.assertEqual(paid.expected_context.payments[0][2], '10')
        self.execute("INSERT INTO account_payment_reversals(payment_id, reason) SELECT id, 'test' FROM account_payments WHERE period = '2026-08'")
        with self.assertRaises(ConflictError):
            self.workflow.validate_preparation(paid, {})
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.workflow.commit_preparation(paid, {})
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.workflow.prepare_adoption('h', 'water', False).expected_context.payments, ())

    def test_ordered_payment_policy_independent_of_period_guard(self):
        # A connection-level projection supplies the policy oracle without bypassing
        # production FK constraints to manufacture impossible database rows.
        facts = self.store.load_preparation_facts('h', 'water', lambda: self.now)
        paid = replace(facts, payments=((1, 'water', '5'),))
        present = self.workflow._form(paid, 'adoption', True)
        absent = self.workflow._form(paid, 'adoption', False)
        self.assertEqual(present.operation_month, '2026-08')
        self.assertEqual(absent.operation_month, '2026-09')
        self.assertIsNone(absent.warning)
        self.assertEqual(self.workflow._form(facts, 'adoption', False).operation_month, '2026-08')

    def test_install_after_removal_and_adoption_history_guard(self):
        self.install()
        with self.assertRaises(ValidationError):
            self.workflow.prepare_adoption('h', 'water', True)
        with self.assertRaises(ValidationError):
            self.workflow.prepare_operation('h', 'water', 'install')
        self.store.remove('water', 'e', '2026-07', self.opening(), expected_revision=1)
        form = self.workflow.prepare_operation('h', 'water', 'install')
        self.assertEqual(form.operation_month, '2026-08')
        self.assertIn('Встановлення', form.warning or '')
        before = self.dump()
        self.workflow.validate_preparation(form, {'main': '100'})
        self.assertEqual(self.dump(), before)
        with self.assertRaises(ValidationError):
            self.workflow.prepare_operation('h', 'water', 'remove')

    def test_zero_unrelated_payments_binding_change_and_single_clock_sample(self):
        self.execute("INSERT INTO periods VALUES ('2026-08')")
        form = self.workflow.prepare_adoption('h', 'water', False)
        self.execute("INSERT INTO account_payments(account_key, period, amount) VALUES ('water', '2026-08', '0')")
        self.execute("INSERT INTO account_payments(account_key, period, amount) VALUES ('gas', '2026-08', '9')")
        self.workflow.validate_preparation(form, {})
        calls = []
        def clock():
            calls.append(1)
            return self.now
        workflow = DesktopMeteringWorkflow(self.store, clock)
        self.assertEqual(workflow.prepare_adoption('h', 'water', False), form)
        self.assertEqual(len(calls), 1)
        workflow.validate_preparation(form, {})
        self.assertEqual(len(calls), 2)
        self.execute("UPDATE metering_service_bindings SET submission_supplier_account_id = NULL WHERE household_id = 'h'")
        # A different valid source mapping changes the context, retaining the month.
        self.store.create_stream(MeasurementStream('other-water', 'h', (MeasurementChannel('main', 'Water', 'м³'),)))
        binding = self.store.get_service_binding('h', 'water')
        assert binding is not None
        changed = replace(binding, components=tuple(replace(c, stream_id='other-water') for c in binding.components))
        self.store.save_service_binding(changed, expected=binding)
        before = self.dump()
        with self.assertRaises(ConflictError):
            workflow.validate_preparation(form, {})
        with self.assertRaises(ConflictError):
            workflow.commit_preparation(form, {})
        self.assertEqual(self.dump(), before)

    def test_validation_errors_and_decreasing_removal_never_write(self):
        self.install()
        self.store.save_monthly_reading('water', 'e', MonthlyReading('2026-07', (ChannelValue('main', Decimal('10')),)), expected_revision=1)
        form = self.workflow.prepare_operation('h', 'water', 'remove')
        before = self.dump()
        for values in ({}, {'main': 'NaN'}, {'main': '-1'}, {'main': ''}, {'main': '9'}, {'main': '10', 'extra': '2'}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.workflow.validate_preparation(form, values)
        self.workflow.validate_preparation(form, {'main': '11'})
        self.assertEqual(self.dump(), before)

    def test_removal_supersedes_same_month_readings_without_writes(self):
        self.configure('electricity')
        self.store.install('electricity', 'electric', '2026-07', (
            ChannelValue('day', Decimal('0')), ChannelValue('night', Decimal('0')),
        ), expected_revision=0)
        self.store.save_monthly_reading('electricity', 'electric', MonthlyReading('2026-09', (
            ChannelValue('day', Decimal('10')), ChannelValue('night', Decimal('20')),
        )), expected_revision=1)
        self.execute("INSERT INTO periods VALUES ('2026-08')")
        before = self.dump()
        form = self.workflow.prepare_operation('h', 'electricity', 'remove')
        self.assertEqual(form.operation_month, '2026-09')
        for day, night in (('10', '20'), ('11', '21')):
            with self.subTest(day=day, night=night):
                result = self.workflow.validate_preparation(form, {'day': day, 'night': night})
                self.assertEqual({value.channel_id: value.value for value in result.values},
                                 {'day': Decimal(day), 'night': Decimal(night)})
                self.assertEqual(self.dump(), before)
        for day, night in (('9', '20'), ('10', '19')):
            with self.subTest(day=day, night=night):
                with self.assertRaises(ValidationError):
                    self.workflow.validate_preparation(form, {'day': day, 'night': night})
                self.assertEqual(self.dump(), before)

    def test_all_relevant_changes_reject_even_same_month(self):
        self.install()
        mutations = [
            lambda: self.execute("UPDATE metering_streams SET revision = revision + 1 WHERE stream_id = 'water'"),
            lambda: self.execute("UPDATE utility_services SET title = title || '!' WHERE key = 'water'"),
            lambda: self.execute("UPDATE tariff_components SET title = title || '!' WHERE service_key = 'water'"),
            lambda: self.execute("INSERT INTO periods VALUES ('2026-08')"),
        ]
        for mutate in mutations:
            form = self.workflow.prepare_operation('h', 'water', 'remove')
            mutate()
            before = self.dump()
            with self.assertRaises(ConflictError):
                self.workflow.validate_preparation(form, {'main': '0'})
            with self.assertRaises(ConflictError):
                self.workflow.commit_preparation(form, {'main': '0'})
            self.assertEqual(self.dump(), before)
        form = self.workflow.prepare_operation('h', 'water', 'remove')
        self.now = date(2026, 10, 1)
        with self.assertRaises(ConflictError):
            self.workflow.validate_preparation(form, {'main': '0'})

    def test_scope_binding_and_day_night_coverage(self):
        form = self.workflow.prepare_adoption('h', 'water', True)
        self.assertEqual(len(form.expected_context.bindings), 1)
        self.assertEqual(len(form.expected_context.mappings), 2)  # supply and drainage share one source
        self.store.create_household(Household('other', 'Other'))
        with self.assertRaises(ValidationError):
            self.workflow.prepare_adoption('other', 'water', True)
        binding = self.store.get_service_binding('h', 'water')
        assert binding is not None
        self.store.save_service_binding(replace(binding, components=binding.components[:1]), expected=binding)
        with self.assertRaises(ValidationError):
            self.workflow.prepare_adoption('h', 'water', True)
        self.configure('electricity')
        electric = self.workflow.prepare_adoption('h', 'electricity', True)
        self.assertEqual({f.channel_id for f in electric.fields}, {'day', 'night'})
        with self.assertRaises(ValidationError):
            self.workflow.validate_preparation(electric, {'day': '1'})
        self.workflow.validate_preparation(electric, {'day': '1', 'night': '0'})

    def test_unrelated_changes_do_not_invalidate_and_query_only_is_sufficient(self):
        form = self.workflow.prepare_adoption('h', 'water', True)
        self.execute("UPDATE utility_services SET title = title || '!' WHERE key = 'gas'")
        self.workflow.validate_preparation(form, {'main': '1'})
        @contextmanager
        def read_only():
            with self.factory() as conn:
                conn.execute('PRAGMA query_only = ON')
                yield conn
        workflow = DesktopMeteringWorkflow(SQLiteMetering(read_only), lambda: self.now)
        self.assertEqual(workflow.prepare_adoption('h', 'water', True), form)
        workflow.validate_preparation(form, {'main': '1'})
        self.workflow.commit_preparation(form, {'main': '1'})


class RecordingStorage:
    """Only the public storage operations are available to application policy."""
    def __init__(self, facts):
        self.facts = facts
        self.commands = []
        self.commits = 0
        self.result = None

    def load_preparation_facts(self, household_id, stream_id, clock):
        return self.facts

    def commit_preparation(self, household_id, stream_id, clock, decide):
        from application.metering_storage import MeterOperationResult
        self.commits += 1
        command = decide(self.facts)
        self.commands.append(command)
        self.result = MeterOperationResult(replace(self.facts.snapshot, revision=1), (('activation',),))
        return self.result

    def unused(self, *args, **kwargs):
        raise AssertionError('Unexpected storage operation')

    list_households = list_suppliers = list_supplier_accounts = unused
    list_streams = list_activations = list_catalog_choices = unused
    create_household = create_supplier = create_supplier_account = unused
    create_stream = get_household = get_supplier = unused
    get_service_binding = save_service_binding = unused


class StorageBoundaryPolicyTests(unittest.TestCase):
    def setUp(self):
        from core.metering_records import PreparationFacts, StreamSnapshot
        self.facts = PreparationFacts(
            '2026-09', '2026-08',
            StreamSnapshot(MeasurementStream('water', 'h', (MeasurementChannel('main', 'Main', 'm3'),)), (), 0),
            (), (), (), False, (), (),
        )
        self.store = RecordingStorage(self.facts)
        self.workflow = DesktopMeteringWorkflow(self.store, lambda: date(2026, 9, 3))

    def test_successful_command_and_result_mapping_without_sqlite(self):
        form = self.workflow.prepare_adoption('h', 'water', True)
        result = self.workflow.commit_preparation(form, {'main': '0'})
        self.assertEqual(self.store.commits, 1)
        command, = self.store.commands
        self.assertEqual((command.action, command.meter_present, command.operation_month,
                          command.values, command.baseline_source),
                         ('adoption', True, '2026-08', (ChannelValue('main', Decimal('0')),), 'manual'))
        self.assertEqual(len(command.new_episode_id), 32)
        assert self.store.result is not None
        self.assertEqual(result.snapshot, self.store.result.snapshot)
        self.assertEqual(result.activation_facts, self.store.result.activation_facts)

    def test_rejected_stale_and_invalid_values_do_not_produce_commands(self):
        form = self.workflow.prepare_adoption('h', 'water', True)
        with self.assertRaises(ValidationError):
            self.workflow.commit_preparation(form, {'main': '-1'})
        self.assertEqual(self.store.commits, 1)
        self.assertEqual(self.store.commands, [])
        self.store.facts = replace(self.facts, calendar_month='2026-10', previous_month='2026-09')
        with self.assertRaises(ConflictError):
            self.workflow.commit_preparation(form, {'main': '0'})
        self.assertEqual(self.store.commits, 2)
        self.assertEqual(self.store.commands, [])
