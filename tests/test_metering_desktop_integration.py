"""Composed management contracts against isolated SQLite, without native toolkits."""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import db
from adapters.sqlite_metering import SQLiteMetering
from application.composition import build_desktop_application, build_desktop_workflow
from application.desktop_contract import ConflictError, ValidationError
from application.desktop_metering_contract import (
    MeteringScreen,
    SubmitMeteringPreparation,
)


class MeteringDesktopIntegrationTests(unittest.TestCase):
    def legacy_screen(self, household_id=None) -> MeteringScreen:
        screen = self.desktop.metering_screen(household_id)
        assert isinstance(screen, MeteringScreen)
        return screen

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'composed.sqlite'
        self.now = datetime(2026, 9, 3)
        db.init_db(self.path, now=self.now)
        self.factory = db.connection_factory(self.path)
        self.desktop = build_desktop_workflow(self.factory, clock=lambda: self.now)
        self.store = SQLiteMetering(self.factory)

    def dump(self):
        with self.factory() as conn:
            return tuple(conn.iterdump())

    def configure(self, service='water'):
        self.desktop.create_metering_household('Home')
        household = self.legacy_screen().household_id
        assert household is not None
        self.desktop.create_metering_stream(household, service)
        form = self.desktop.metering_binding_form(household, service)
        selections = {c.component_id: next((s.stream_id, s.channel_id) for s in form.sources if s.channel_id == c.channel_key) for c in form.components}
        self.desktop.submit_metering_binding(form.submission(selections, None, None))
        return household, form.sources[0].stream_id

    def test_both_builders_restart_empty_and_never_adopt(self):
        self.assertEqual(self.legacy_screen().households, ())
        before = self.dump()
        rebuilt = build_desktop_application(self.factory, clock=lambda: self.now)
        self.assertEqual(rebuilt.workflows.metering_screen(), self.legacy_screen())
        self.assertEqual(self.dump(), before)
        with self.factory() as conn:
            for table in ('metering_households', 'metering_streams', 'metering_activations', 'charges', 'account_payments'):
                self.assertEqual(conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_required_fields_and_household_isolation(self):
        before = self.dump()
        for operation in (lambda: self.desktop.create_metering_household('  '),
                          lambda: self.desktop.create_metering_supplier(''),
                          lambda: self.desktop.create_metering_account('', '', ''),
                          lambda: self.desktop.create_metering_stream('', 'water')):
            with self.assertRaises(ValidationError):
                operation()
            self.assertEqual(self.dump(), before)
        household, stream = self.configure()
        self.desktop.create_metering_household('Other')
        other = next(h.key for h in self.legacy_screen().households if h.key != household)
        self.assertEqual(self.legacy_screen(other).streams, ())
        form = self.desktop.metering_binding_form(other, 'water')
        with self.assertRaises(ValidationError):
            self.desktop.submit_metering_binding(form.submission({c.component_id: (stream, 'main') for c in form.components}, None, None))

    def test_activated_account_roles_change_without_measurement_or_financial_mutation(self):
        household, stream = self.configure()
        self.desktop.create_metering_supplier('Supplier')
        supplier = self.legacy_screen().suppliers[0].key
        for number in ('PAY', 'SUBMIT'):
            self.desktop.create_metering_account(household, supplier, number)
        preparation = self.desktop.prepare_adoption(household, stream, True)
        self.desktop.submit_metering_preparation(SubmitMeteringPreparation(preparation, {'main': '1000'}, False))
        snapshot = self.store.load_stream(stream)
        form = self.desktop.metering_binding_form(household, 'water')
        self.assertTrue(form.sources_pinned)
        assert form.expected is not None
        selections = {c.component_id: (c.stream_id, c.channel_id) for c in form.expected.components}
        self.desktop.submit_metering_binding(form.submission(selections, form.accounts[0].key, form.accounts[1].key))
        self.assertEqual(self.store.load_stream(stream), snapshot)
        binding = self.store.get_service_binding(household, 'water')
        assert binding is not None
        self.assertEqual(binding.payment_supplier_account_id, form.accounts[0].key)
        self.assertEqual(binding.submission_supplier_account_id, form.accounts[1].key)
        before = self.dump()
        with self.assertRaises(ConflictError):
            self.desktop.submit_metering_binding(form.submission(selections, None, None))
        self.assertEqual(self.dump(), before)
        self.desktop.create_metering_stream(household, 'water')
        fresh = self.desktop.metering_binding_form(household, 'water')
        other = next(s for s in fresh.sources if s.stream_id != stream)
        before = self.dump()
        with self.assertRaises(ValidationError):
            self.desktop.submit_metering_binding(fresh.submission({c.component_id: (other.stream_id, other.channel_id) for c in fresh.components}, None, None))
        self.assertEqual(self.dump(), before)
        with self.factory() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM charges').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT count(*) FROM account_payments').fetchone()[0], 0)

    def test_complete_binding_shared_water_and_separate_day_night(self):
        household, _stream = self.configure()
        form = self.desktop.metering_binding_form(household, 'water')
        before = self.dump()
        with self.assertRaises(ValidationError):
            self.desktop.submit_metering_binding(form.submission({}, None, None))
        self.assertEqual(self.dump(), before)
        self.desktop.create_metering_stream(household, 'electricity')
        electricity = self.desktop.metering_binding_form(household, 'electricity')
        self.assertEqual({s.channel_id for s in electricity.sources if s.unit == electricity.components[0].measurement_unit}, {'day', 'night'})
        selections = {c.component_id: next((s.stream_id, s.channel_id) for s in electricity.sources if s.channel_id == c.channel_key) for c in electricity.components}
        self.desktop.submit_metering_binding(electricity.submission(selections, None, None))
        saved = self.store.get_service_binding(household, 'electricity')
        assert saved is not None
        self.assertEqual({c.channel_id for c in saved.components}, {'day', 'night'})

    def test_invalid_current_endpoint_can_be_corrected_with_same_context(self):
        household, stream = self.configure()
        preparation = self.desktop.prepare_adoption(household, stream, True)
        self.desktop.submit_metering_preparation(SubmitMeteringPreparation(preparation, {'main': '1000'}, False))
        form = self.desktop.period_form()
        values = {field.key: str(field.initial or 0) for group in form.groups for field in group.fields if '.quantity.' in field.key}
        before = self.dump()
        for invalid in ('', '999'):
            with self.subTest(endpoint=invalid):
                values['water.reading.main'] = invalid
                command = form.submission(values)
                with self.assertRaises(ValidationError):
                    self.desktop.submit_period(command)
                self.assertEqual(self.dump(), before)
                self.assertEqual(command.values['water.reading.main'], invalid)
        values['water.reading.main'] = '1023'
        result = self.desktop.submit_period(form.submission(values))
        self.assertTrue(result.refresh)
        self.assertNotEqual(self.dump(), before)
