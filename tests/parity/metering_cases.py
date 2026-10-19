"""Observable synthetic widget-to-SQLite lifecycle, shared by both native adapters."""
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_metering import SQLiteMetering
from application.composition import build_desktop_workflow
from application.desktop_contract import ConflictError, RefreshTarget, ValidationError
from application.desktop_metering_contract import MeteringScreen
from core.catalog import ChargeKind
from core.period_workflow import NamedValue, UtilityPeriodInput


class MeteringCases:
    # The native test classes supply this driver; widgets intentionally remain
    # toolkit-neutral here, while each driver uses its concrete toolkit API.
    if TYPE_CHECKING:
        addCleanup: Callable[..., Any]
        assertEqual: Callable[..., Any]
        assertNotEqual: Callable[..., Any]
        assertIn: Callable[..., Any]
        assertNotIn: Callable[..., Any]
        assertTrue: Callable[..., Any]
        assertFalse: Callable[..., Any]
        assertIsNotNone: Callable[..., Any]
        make_page: Callable[..., Any]
        present: Callable[..., Any]
        fill: Callable[..., Any]
        click: Callable[..., Any]
        select: Callable[..., Any]
        select_source: Callable[..., Any]
        text: Callable[..., Any]
        check: Callable[..., Any]
        all_text: Callable[..., Any]
        editor_widget: Callable[..., Any]
        make_period: Callable[..., Any]
        period_widget: Callable[..., Any]
        enabled: Callable[..., Any]
        render_details: Callable[..., Any]
        render_report: Callable[..., Any]
        render_dashboard: Callable[..., Any]
        submit_billed_control: Callable[..., Any]
        submit_payment_control: Callable[..., Any]

    def legacy_screen(self, household_id=None) -> MeteringScreen:
        screen = self.workflows.metering_screen(household_id)
        assert isinstance(screen, MeteringScreen)
        return screen

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'native.sqlite'
        self.now = datetime(2026, 9, 3)
        db.init_db(self.path, now=datetime(2026, 8, 1))
        self.factory = db.connection_factory(self.path)
        self.workflows = build_desktop_workflow(self.factory, clock=lambda: self.now)
        self.store = SQLiteMetering(self.factory)
        self.effects = []
        self.page = self.make_page(self.workflows, self.effects.append)
        self.page.refresh()
        self.present(self.page.widget)

    def dump(self):
        with self.factory() as conn:
            return tuple(conn.iterdump())

    def financial(self):
        with self.factory() as conn:
            return {table: tuple(tuple(row) for row in conn.execute(f'SELECT * FROM {table}'))
                    for table in ('charges', 'charge_lines', 'meter_readings', 'account_payments', 'account_payment_reversals')}

    def setup_controls(self, service='water'):
        self.fill(self.page.name, 'Home')
        self.fill(self.page.address, 'Synthetic address')
        self.click(self.page.create_household)
        self.fill(self.page.supplier_name, 'Supplier')
        self.click(self.page.create_supplier)
        self.fill(self.page.account_number, 'PAY-1')
        self.click(self.page.create_account)
        self.fill(self.page.account_number, 'SUBMIT-2')
        self.click(self.page.create_account)
        self.select(self.page.services, service)
        self.click(self.page.create_stream)
        self.click(self.page.bind)
        editor = self.page.dialogs[-1]
        for component in editor.form.components:
            channel = component.channel_key
            source = next(s for s in editor.form.sources if s.channel_id == channel)
            self.select_source(editor, component.component_id, (source.stream_id, source.channel_id))
        accounts = self.legacy_screen().accounts
        self.select(editor.payment, accounts[0].key)
        self.select(editor.submission, accounts[1].key)
        self.click(editor.save)
        self.assertEqual('', self.text(editor.error))
        screen = self.legacy_screen()
        assert screen.household_id is not None
        self.household = screen.household_id
        self.stream = screen.streams[-1].snapshot.stream.stream_id
        return screen

    def prepare(self, control, values, confirmed=False):
        self.click(control)
        editor = self.page.dialogs[-1]
        self.assertEqual('2026-08', editor.form.operation_month)
        self.assertIsNotNone(editor.form.warning)
        self.assertIn('2026-08', self.all_text(self.editor_widget(editor)))
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.check(editor.confirm, confirmed)
        self.click(editor.save)
        return editor

    def period(self):
        self.period_errors = []
        model = self.workflows.period_form()
        def submit(command):
            try:
                self.effects.append(self.workflows.submit_period(command))
            except ConflictError as error:
                self.period_errors.append(error)
                widget.mark_stale()
            except ValidationError as error:
                self.period_errors.append(error)
        widget = self.make_period(model, submit)
        self.present(self.period_widget(widget))
        for group in model.groups:
            for field in group.fields:
                if '.quantity.' in field.key:
                    self.fill(widget._entries[field.key], str(field.initial or 0))
        return model, widget

    def test_configuration_roles_refresh_and_restart(self):
        before = self.financial()
        screen = self.setup_controls()
        binding = self.store.get_service_binding(self.household, 'water')
        assert binding is not None
        self.assertNotEqual(binding.payment_supplier_account_id, binding.submission_supplier_account_id)
        self.assertEqual(len({(c.stream_id, c.channel_id) for c in binding.components}), 1)
        self.assertEqual(self.financial(), before)
        self.page.refresh()
        self.assertEqual(self.page.household_id, self.household)
        restarted = build_desktop_workflow(self.factory, clock=lambda: self.now)
        self.assertEqual(restarted.metering_screen(), screen)
        rebuilt = self.make_page(restarted, self.effects.append)
        rebuilt.refresh()
        self.present(rebuilt.widget)
        self.assertIn('PAY-1', self.all_text(rebuilt.widget))
        self.assertIn('SUBMIT-2', self.all_text(rebuilt.widget))
        self.assertTrue(all(RefreshTarget.METERS in effect.refresh for effect in self.effects))

    def test_replacement_27_real_period_and_rendered_saved_destinations(self):
        SQLiteNormalizedPeriodWorkflow(self.factory, lambda: self.now).save(
            '2026-07', (UtilityPeriodInput('water', (NamedValue('main', Decimal('800')),)),))
        before = self.financial()
        self.setup_controls()
        for control, value in ((self.page.adopt_present, '1000'), (self.page.remove, '1012'),
                               (self.page.install, '50'), (self.page.remove, '57'), (self.page.install, '1015')):
            editor = self.prepare(control, {'main': value})
            self.assertEqual('', self.text(editor.error))
        self.assertEqual(self.financial(), before)
        model, form = self.period()
        self.assertEqual(model.period, '2026-08')
        self.fill(form._entries['water.reading.main'], '1023')
        self.click(form._save)
        self.assertEqual(self.period_errors, [])
        detail = NormalizedPeriodReader(self.factory).get_utility_details('2026-08', 'water')
        assert detail is not None and detail.episode_provenance is not None
        self.assertEqual({line.quantity for line in detail.lines if line.kind is ChargeKind.METERED}, {Decimal('27')})
        self.assertEqual(len(detail.episode_provenance.episodes), 3)
        self.assertEqual([r.value for r in detail.readings], [Decimal('1023')])
        # A later live removal must not change August's saved report endpoint.
        self.click(self.page.remove)
        removal = self.page.dialogs[-1]
        self.assertEqual(removal.form.operation_month, '2026-09')
        self.fill(removal.entries['main'], '1030')
        self.click(removal.save)
        restarted = build_desktop_workflow(self.factory, clock=lambda: self.now)
        details = self.render_details(restarted.details('2026-08'))
        self.assertIn('27', self.all_text(details))
        report = self.render_report(restarted.quick_report('2026-08'))
        self.assertIn('1023', self.all_text(report))
        self.page.refresh()
        history = self.text(self.page.history)
        self.assertIn('Епізод 3', history)
        self.assertIn('1012', history)
        self.assertIn('57', history)

    def test_absence_removed_month_and_later_empty_month(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        self.prepare(self.page.remove, {'main': '1012'})
        self.assertIn('знято 2026-08', self.text(self.page.history))
        reminders = self.workflows.dashboard().reminders
        self.assertFalse(any('Водоканал' in r.message for r in reminders))
        rendered = self.all_text(self.render_dashboard())
        for reminder in reminders:
            self.assertIn(reminder.message, rendered)
        model, form = self.period()
        water = next(g for g in model.groups if g.service_key == 'water')
        self.assertEqual(water.fields, ())
        self.assertTrue(water.reading_status)
        self.assertIn(water.reading_status, self.all_text(self.period_widget(form)))
        self.click(form._save)
        details = NormalizedPeriodReader(self.factory).get_utility_details('2026-08', 'water')
        assert details is not None
        self.assertEqual({line.quantity for line in details.lines if line.kind is ChargeKind.METERED}, {Decimal('12')})
        self.assertNotIn('1012', self.all_text(self.render_report(self.workflows.quick_report('2026-08'))))
        self.submit_billed_control(self.workflows.billed_form('2026-08', 'water'), self.workflows.submit_billed)
        self.submit_payment_control(self.workflows.payment_form('2026-08', 'water'), self.workflows.submit_payment)
        paid = NormalizedPeriodReader(self.factory).get_utility_details('2026-08', 'water')
        assert paid is not None
        self.assertEqual(paid.billed, Decimal('50'))
        with self.factory() as conn:
            self.assertEqual(conn.execute("SELECT amount FROM account_payments WHERE account_key='water'").fetchone()[0], '50')
        self.now = datetime(2026, 10, 3)
        later, widget = self.period()
        self.assertEqual(later.period, '2026-09')
        self.assertNotIn('water.reading.main', widget._entries)
        self.click(widget._save)
        self.assertEqual(self.period_errors, [])
        detail = NormalizedPeriodReader(self.factory).get_utility_details('2026-09', 'water')
        assert detail is not None
        self.assertEqual(detail.readings, ())

    def seed_candidates(self, service, values):
        with self.factory() as conn:
            conn.execute("INSERT INTO periods VALUES ('2026-07')")
            channels = dict(conn.execute('SELECT key,id FROM meter_channels WHERE service_key=?', (service,)))
            for key, value in values.items():
                conn.execute("INSERT INTO meter_readings VALUES ('2026-07',?,?)", (channels[key], value))
            conn.commit()

    def test_confirmed_candidate_rejects_unchecked_then_commits(self):
        self.setup_controls()
        self.seed_candidates('water', {'main': '42'})
        before = self.dump()
        count = len(self.effects)
        editor = self.prepare(self.page.adopt_present, {'main': '42'})
        self.assertTrue(self.text(editor.error))
        self.assertEqual(self.text(editor.entries['main']), '42')
        self.assertEqual(self.dump(), before)
        self.assertEqual(len(self.effects), count)
        self.assertTrue(self.enabled(editor.save))
        self.check(editor.confirm, True)
        self.click(editor.save)
        self.assertEqual(self.store.list_activations(self.household)[0][2], 'confirmed_legacy')

    def test_manual_override_does_not_require_candidate_confirmation(self):
        self.setup_controls()
        self.seed_candidates('water', {'main': '42'})
        self.prepare(self.page.adopt_present, {'main': '43'})
        self.assertEqual(self.store.list_activations(self.household)[0][2], 'manual')

    def test_absent_adoption_has_no_endpoint_or_episode(self):
        self.setup_controls()
        editor = self.prepare(self.page.adopt_absent, {})
        self.assertEqual(editor.entries, {})
        self.assertEqual(self.store.load_stream(self.stream).episodes, ())
        self.assertEqual(self.store.list_activations(self.household)[0][2], 'absent')

    def test_mixed_candidates_day_night_and_partial_rejection(self):
        self.setup_controls('electricity')
        self.seed_candidates('electricity', {'day': '42'})
        before = self.dump()
        editor = self.prepare(self.page.adopt_present, {'day': '42', 'night': ''})
        self.assertEqual(set(editor.entries), {'day', 'night'})
        self.assertTrue(self.text(editor.error))
        self.assertEqual(self.dump(), before)
        self.fill(editor.entries['night'], '20')
        self.click(editor.save)
        self.assertTrue(self.text(editor.error))
        self.assertEqual(self.dump(), before)
        self.check(editor.confirm, True)
        self.click(editor.save)
        self.assertEqual(self.store.list_activations(self.household)[0][2], 'mixed_confirmed_legacy')
        opening = self.store.load_stream(self.stream).episodes[0].opening_values
        self.assertEqual({v.channel_id: v.value for v in opening}, {'day': Decimal('42'), 'night': Decimal('20')})

    def test_validation_retains_values_and_no_effects(self):
        before = self.dump()
        self.fill(self.page.name, '  ')
        self.click(self.page.create_household)
        self.assertTrue(self.text(self.page.error))
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.effects, [])
        self.setup_controls()
        self.click(self.page.bind)
        binding = self.page.dialogs[-1]
        first = next(iter(binding.sources))
        self.select_source(binding, first, None)
        before = self.dump()
        effects = len(self.effects)
        self.click(binding.save)
        self.assertTrue(self.text(binding.error))
        self.assertEqual(self.dump(), before)
        self.assertEqual(len(self.effects), effects)
        self.prepare(self.page.adopt_present, {'main': '1000'})
        self.click(self.page.remove)
        editor = self.page.dialogs[-1]
        before = self.dump()
        effects = len(self.effects)
        for value in ('', 'invalid', '999'):
            self.fill(editor.entries['main'], value)
            self.click(editor.save)
            self.assertEqual(self.text(editor.entries['main']), value)
            self.assertTrue(self.text(editor.error))
            self.assertTrue(self.enabled(editor.save))
            self.assertEqual(self.dump(), before)
            self.assertEqual(len(self.effects), effects)

    def test_clock_conflict_disables_stale_preparation_reopen_is_fresh(self):
        self.setup_controls()
        self.click(self.page.adopt_present)
        editor = self.page.dialogs[-1]
        self.fill(editor.entries['main'], '1000')
        self.now = datetime(2026, 10, 1)
        before = self.dump()
        self.click(editor.save)
        self.assertFalse(self.enabled(editor.save))
        self.assertEqual(self.text(editor.entries['main']), '1000')
        self.assertEqual(self.dump(), before)
        self.click(self.page.adopt_present)
        fresh = self.page.dialogs[-1]
        self.assertEqual(fresh.form.operation_month, '2026-09')
        self.assertTrue(self.enabled(fresh.save))

    def test_displayed_period_context_survives_real_submit_and_stale_reject(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        model, form = self.period()
        self.fill(form._entries['water.reading.main'], '1023')
        self.prepare(self.page.remove, {'main': '1012'})
        before = self.dump()
        self.click(form._save)
        self.assertEqual(len(self.period_errors), 1)
        self.assertFalse(self.enabled(form._save))
        self.assertEqual(self.text(form._entries['water.reading.main']), '1023')
        self.assertEqual(self.dump(), before)
        fresh, _widget = self.period()
        self.assertNotEqual(fresh.expected_metering_context, model.expected_metering_context)

    def test_current_month_preparation_has_no_warning_or_month_picker(self):
        self.setup_controls()
        with self.factory() as conn:
            conn.execute("INSERT INTO periods VALUES ('2026-08')")
            conn.commit()
        self.click(self.page.adopt_present)
        editor = self.page.dialogs[-1]
        self.assertEqual(editor.form.operation_month, '2026-09')
        self.assertIsNotNone(editor.form.baseline_source_month)
        self.assertEqual(editor.form.warning, None)
        self.assertEqual(set(editor.entries), {'main'})
        self.assertIn('2026-09', self.all_text(self.editor_widget(editor)))

    def test_household_selection_and_activated_account_editor_stale_binding(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        snapshot = self.store.load_stream(self.stream)
        self.click(self.page.bind)
        editor = self.page.dialogs[-1]
        for control in editor.sources.values():
            self.assertFalse(self.enabled(control))
        self.select(editor.payment, None)
        self.click(editor.save)
        self.assertEqual('', self.text(editor.error))
        self.assertEqual(self.store.load_stream(self.stream), snapshot)
        binding = self.store.get_service_binding(self.household, 'water')
        assert binding is not None
        self.assertEqual(binding.payment_supplier_account_id, None)
        self.assertIsNotNone(binding.submission_supplier_account_id)
        self.click(self.page.bind)
        stale = self.page.dialogs[-1]
        self.workflows.create_metering_account(self.household, self.legacy_screen().suppliers[0].key, 'NEW')
        before = self.dump()
        self.click(stale.save)
        self.assertFalse(self.enabled(stale.save))
        self.assertEqual(self.dump(), before)
        self.fill(self.page.name, 'Other')
        self.click(self.page.create_household)
        other = next(h.key for h in self.legacy_screen().households if h.key != self.household)
        self.select(self.page.households, other)
        self.assertEqual(self.page.household_id, other)
        self.page.refresh()
        self.assertEqual(self.page.household_id, other)
        self.assertEqual(self.page.screen.streams, ())
        self.select(self.page.households, self.household)
        self.assertEqual(self.page.household_id, self.household)

    def test_current_period_endpoint_validation_retains_input_and_enabled_retry(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        _model, form = self.period()
        before = self.dump()
        effects = len(self.effects)
        for invalid in ('', '999'):
            self.fill(form._entries['water.reading.main'], invalid)
            self.click(form._save)
            self.assertTrue(isinstance(self.period_errors[-1], ValidationError))
            self.assertEqual(self.text(form._entries['water.reading.main']), invalid)
            self.assertTrue(self.enabled(form._save))
            self.assertEqual(self.dump(), before)
            self.assertEqual(len(self.effects), effects)
        self.fill(form._entries['water.reading.main'], '1023')
        self.click(form._save)
        self.assertEqual(len(self.period_errors), 2)
        self.assertEqual(len(self.effects), effects + 1)
        detail = NormalizedPeriodReader(self.factory).get_utility_details('2026-08', 'water')
        assert detail is not None
        self.assertEqual([reading.value for reading in detail.readings], [Decimal('1023')])
