"""Toolkit-neutral real-control scenarios for the accepted household destinations.

Native harnesses supply make_page(kind), click(control), choose(control,key),
fill(entry,value), rendered(widget), and close_pages(). Editors expose entries,
choices, and save; page controls are keyed by stable application identities.
"""
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any

from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import ServiceSetup
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.metering import ChannelValue, MeasurementChannel
from core.service_catalogue import CatalogService, ServiceTariffPlan
from tests.household_records import add_stream, adjustments, payments, streams
from tests.test_household_periods import HouseholdFixture


class HouseholdCases(HouseholdFixture):
    def setUp(self):
        super().setUp()
        @contextmanager
        def connections():
            with self.conn:
                yield self.conn
        self.store.connection_factory = connections
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        self.save(self.a, '2026-01', '110')
        self.save(self.b, '2026-01', '107')
        self.now = datetime(2026, 2, 21)
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        self.workflow.select_household(self.a)
        assert self.workflow.context is not None
        self.pages = []
        self.addCleanup(self.close_pages)

    def canonical_fixed_service(self):
        provider = self.workflow.create_provider('Canonical provider').supplier_id
        self.workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('canonical', 'Canonical service')), (provider,), (),
        )
        self.workflow.create_service_tariff_plan(ServiceTariffPlan(
            'canonical-plan', provider, 'canonical', 'Canonical plan',
            (TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED, '', None,
                                       (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
        ))
        personal = self.workflow.create_supplier_account(self.workflow.context, provider, 'Canonical account')
        account = self.workflow.create_account(self.workflow.context, 'Canonical account', personal.supplier_account_id)
        setup = ServiceSetup(self.a, provider, account.account_id, 'fixed', '2026-02', 'canonical',
                             plan_id='canonical-plan')
        return self.workflow.commit_service(self.workflow.prepare_service(setup))

    def make_page(self, kind):
        raise NotImplementedError

    def click(self, control):
        raise NotImplementedError

    def choose(self, control, key):
        raise NotImplementedError

    def fill(self, entry, value):
        raise NotImplementedError

    def rendered(self, widget):
        raise NotImplementedError

    def close_pages(self):
        raise NotImplementedError

    def open(self, page, key):
        if isinstance(key, tuple) and key not in page.controls:
            # The command of a service is on its page, which opens from the service list.
            if (key[0], 'open') not in page.controls:
                self.click(page.controls['back'])
            self.click(page.controls[key[0], 'open'])
        self.click(page.controls[key])
        return page.dialogs[-1]

    def submit(self, editor, **values):
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.click(editor.save)
        self.assertEqual('', self.rendered(editor.error))

    def native_facts(self):
        tables = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'household_workspace_state' ORDER BY name")]
        return {t: tuple(tuple(r) for r in self.conn.execute(f'SELECT * FROM {t} ORDER BY rowid')) for t in tables}

    def restart_role_workflow(self, household):
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 21))
        self.workflow.select_household(household)

    def exercise_native_skip_recovery(self, click_action, errors):
        from unittest.mock import patch

        from adapters.household_ledger import HouseholdLedger
        from core.households import HouseholdConflictError
        for caption in ('Пропустити', 'Скасувати пропуск'):
            before = self.native_facts()
            errors.reset_mock()
            with patch.object(HouseholdLedger, 'submit', side_effect=HouseholdConflictError('Late revision')):
                click_action(caption)
            errors.assert_called_once()
            self.assertEqual(before, self.native_facts())
            errors.reset_mock()
            click_action(caption)
            errors.assert_not_called()
        self.assertEqual(Decimal('-123'), self.workflow.account_settlement(self.accounts[self.a].account_id).balance)

    def exercise_native_financial_recovery(self, open_form, errors, *, account_editor):
        """Actual shell dialogs retain corrections and reject retained revisions."""
        account = self.accounts[self.a].account_id
        def balance(value):
            self.assertEqual(Decimal(value), self.workflow.account_settlement(account).balance)
        def rejected(editor, field, value):
            self.fill(editor['fields'][field], value)
            before = self.native_facts()
            errors.reset_mock()
            self.click(editor['submit'])
            errors.assert_called_once()
            self.assertTrue(editor['visible']())
            self.assertEqual(value, self.entry_text(editor['fields'][field]))
            self.assertEqual(before, self.native_facts())
        balance('-123')
        payment = open_form('payment')
        payment['custom']()
        rejected(payment, 'amount', '')
        self.assertTrue(payment['selected']())
        balance('-123')
        self.fill(payment['fields']['amount'], '25')
        self.click(payment['submit'])
        balance('-98')
        paid, = payments(self.workflow, account)
        self.assertEqual(Decimal('25'), paid.amount)
        adjustment_caption, reversal_caption = 'Зберегти коригування', 'Скасувати операцію'

        def rejected_adjustment(editor, caption, reason):
            self.fill(editor.entries['reason'], reason)
            before = self.native_facts()
            self.click(self.find_button(editor.window, caption))
            self.assertTrue(self.rendered(editor.error))
            self.assertEqual(reason, self.entry_text(editor.entries['reason']))
            self.assertEqual(before, self.native_facts())

        payment_reversal = account_editor(('payment', paid.fact_id, 'reverse'))
        rejected_adjustment(payment_reversal, reversal_caption, '')
        balance('-98')
        self.fill(payment_reversal.entries['reason'], 'Duplicate')
        self.click(self.find_button(payment_reversal.window, reversal_caption))
        balance('-123')
        adjustment = account_editor('adjustment')
        self.fill(adjustment.entries['amount'], '10')
        rejected_adjustment(adjustment, adjustment_caption, '')
        self.assertEqual('10', self.entry_text(adjustment.entries['amount']))
        self.assertEqual('2026-01', self.entry_text(adjustment.entries['month']))
        self.fill(adjustment.entries['reason'], 'Opening credit')
        self.click(self.find_button(adjustment.window, adjustment_caption))
        balance('-113')
        fact, = adjustments(self.workflow, account)
        reversal = account_editor(('adjustment', fact.fact_id, 'reverse'))
        rejected_adjustment(reversal, reversal_caption, '')
        balance('-113')
        self.fill(reversal.entries['reason'], 'Correction')
        self.click(self.find_button(reversal.window, reversal_caption))
        balance('-123')
        # The retained forms cannot borrow the fresh revision reconstructed during submit.
        payment, billed = open_form('payment'), open_form('billed')
        payment['custom']()
        self.fill(payment['fields']['amount'], '25')
        self.fill(billed['fields']['amount'], '130')
        fresh = open_form('billed')
        self.fill(fresh['fields']['amount'], '125')
        self.click(fresh['submit'])
        rejected(payment, 'amount', '25')
        rejected(billed, 'amount', '130')
        adjustment = account_editor('adjustment')
        self.conn.execute('UPDATE household_accounts SET revision=revision+1 WHERE account_id=?', (account,))
        self.conn.commit()
        self.fill(adjustment.entries['amount'], '10')
        rejected_adjustment(adjustment, adjustment_caption, 'Opening credit')
        fresh = account_editor('adjustment')
        self.fill(fresh.entries['amount'], '10')
        self.fill(fresh.entries['reason'], 'Opening credit')
        self.click(self.find_button(fresh.window, adjustment_caption))
        balance('-113')
        fresh = open_form('payment')
        fresh['custom']()
        self.fill(fresh['fields']['amount'], '25')
        self.click(fresh['submit'])
        balance('-88')

    def exercise_retained_history_authority(self, render, dispatch, errors, route):
        from dataclasses import replace
        from unittest.mock import Mock

        from application.desktop.contract import ActionKey, DesktopActionCommand
        from tests.parity.history_cases import HISTORY_CONTEXT, maximal_history_screen

        screen = replace(self.workflow.history(), context=None, periods=maximal_history_screen().periods)
        callbacks = Mock()
        control = render(screen, callbacks)
        self.click(control)
        callbacks.open_retained_history_details.assert_called_once_with('2026-06', HISTORY_CONTEXT)
        context = self.workflow.context
        self.assertIsNotNone(context)
        callbacks.reset_mock()
        callbacks.open_retained_history_details.side_effect = dispatch
        control = render(self.workflow.history(), callbacks)
        self.click(control)
        callbacks.open_retained_history_details.assert_called_once_with('2026-01', context)
        self.assertFalse(errors.called, str(errors.call_args))
        self.workflow.select_household(self.b)
        self.workflow.select_household(self.a)
        before, retained_route = self.native_facts(), route()
        self.click(control)
        errors.assert_called_once()
        self.assertEqual(retained_route, route())
        self.assertEqual(before, self.native_facts())
        errors.reset_mock()
        callbacks.reset_mock()
        assert context is not None
        command = DesktopActionCommand(context, ActionKey.DETAILS, '2025-12', '')
        period = replace(screen.periods[0], actions=(replace(screen.periods[0].actions[0], command=command),))
        control = render(replace(screen, periods=(period,), context=self.workflow.context), callbacks)
        self.click(control)
        callbacks.open_retained_history_details.assert_called_once_with('2025-12', context)
        errors.assert_called_once()
        self.assertEqual(retained_route, route())
        self.assertEqual(before, self.native_facts())

    def prepare_native_recovery(self):
        from core.metering import MeasurementStream
        self.meters.create_stream(MeasurementStream('c', self.a, (MeasurementChannel('main', 'main', 'м³'),)))
        self.add_service(self.a, 'c', 'Fresh meter')
        self.install(self.a, 'c')

    def exercise_native_period_recovery(self, dialog, errors, refreshed):
        before = self.native_facts()
        for invalid in ('', 'bad', '90'):
            for key, entry in dialog._entries.items():
                self.fill(entry, invalid if '.c.' in key else '120')
            self.click(dialog._save)
            self.assertTrue(errors())
            self.assertEqual(before, self.native_facts())
            self.assertFalse(refreshed())
            self.assertTrue(self.control_enabled(dialog._save))
            for key, entry in dialog._entries.items():
                if '.c.' in key:
                    self.assertEqual(invalid, self.entry_text(entry))
        for key, entry in dialog._entries.items():
            self.fill(entry, '110' if '.c.' in key else '120')
        self.click(dialog._save)
        self.assertTrue(refreshed())
        self.assertEqual('246.00 грн', self.workflow.details('2026-02').summary.rows[-1].values[3])
        self.workflow.select_household(self.b)
        self.assertEqual('87.00 грн', self.workflow.details('2026-01').summary.rows[-1].values[3])
        self.assertEqual(['107'], [i.text for c in self.workflow.quick_report('2026-01').cards for i in c.items])

    def assert_empty_month_facts(self, household, saved):
        self.assertEqual(int(saved), self.conn.execute('SELECT count(*) FROM household_periods WHERE household_id=?', (household,)).fetchone()[0])
        for table in ('charges', 'charge_inputs', 'payments', 'adjustments'):
            self.assertEqual(0, self.conn.execute('SELECT count(*) FROM household_' + table + ' WHERE household_id=?', (household,)).fetchone()[0])
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM metering_streams WHERE household_id=?', (household,)).fetchone()[0])

    def make_period_dialog(self, form):
        raise NotImplementedError

    def entry_text(self, entry):
        raise NotImplementedError

    def control_enabled(self, control):
        raise NotImplementedError

    def refresh(self, page) -> Any:
        raise NotImplementedError

    def command(self, editor, caption):
        raise NotImplementedError

    def end_service(self, page, service_id, month, *, shared=False):
        if shared:
            # Supply continues under another agreement. Seed the retired agreement
            # so this scenario can exercise the native resumption controls.
            form = self.workflow.disconnection_form(service_id, month)
            self.workflow.submit_activity(form)
            self.refresh(page)
            return
        editor = self.open(page, (service_id, 'cease'))
        self.fill(editor.entries['closure_date'], {'2026-01': '2026-01-31', '2026-02': '2026-02-28'}[month])
        self.click(self.command(editor, 'Перевірити'))
        self.assertEqual('', self.rendered(editor.error))
        for key, entry in editor.entries.items():
            if key != 'closure_date':
                self.fill(entry, '120')
        self.submit(editor)

    def test_services_disable_gap_resume_and_shared_stream_continuity(self):
        page = self.make_page('services')
        service_id = self.services[self.a].service_id
        self.end_service(page, service_id, '2026-01')
        self.assertFalse(self.workflow.resolve_service(service_id, '2026-02').activity.active)
        self.now = datetime(2026, 4, 21)
        resume = self.open(page, (service_id, 'resume'))
        self.submit(resume, month='2026-04')
        self.fill(resume.entries[('a', 'main')], '5')
        self.submit(resume)
        snapshots = streams(self.workflow)
        snapshot = next(s for s in snapshots if s.stream.stream_id == 'a')
        self.assertEqual(2, len(snapshot.episodes))
        self.assertEqual(Decimal('5'), snapshot.episodes[-1].opening_values[0].value)
        history = self.open(page, (service_id, 'history'))
        self.assertIn('2026-04', self.rendered(history.window))
        # Shared active consumer means no independent gap episode is needed.
        shared = self.store.create_service(self.a, 'water', 'Shared consumer', '2026-04', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')))
        self.refresh(page)
        self.now = datetime(2026, 5, 21)
        self.end_service(page, shared.service_id, '2026-04', shared=True)
        self.now = datetime(2026, 6, 21)
        resume = self.open(page, (shared.service_id, 'resume'))
        self.submit(resume, month='2026-06')
        self.assertEqual({'month'}, set(resume.entries))
        self.submit(resume)
        self.assertEqual(2, len(next(s for s in streams(self.workflow) if s.stream.stream_id == 'a').episodes))

    @staticmethod
    def choice_labels(control):
        """Read the real toolkit model, including choices not currently selected."""
        if hasattr(control, 'itemText'):
            return tuple(control.itemText(i) for i in range(control.count()))
        model = control.get_model()
        return tuple(model.get_string(i) for i in range(model.get_n_items()))

    def test_tariff_list_exposes_all_dated_rates_without_opening_editor(self):
        self.store.create_plan('water', 'Schedule fixture', rates={
            'supply': (TariffRateDefinition('2025-12-01', Decimal('1.23450')),
                       TariffRateDefinition('2026-01-01', Decimal('0')),
                       TariffRateDefinition('2026-03-01', None)),
            'drainage': (),
            'subscription': (TariffRateDefinition('2027-01-01', Decimal('7.8900')),),
        })
        page = self.make_page('tariffs')
        text = self.rendered(page.widget)
        for value in ('Schedule fixture', '2025-12-01', '1.23450', '2026-01-01',
                      '2026-03-01', '2027-01-01', '7.8900', 'грн/місяць', 'м³'):
            with self.subTest(value=value):
                self.assertIn(value, text)
        self.assertRegex(text, r'2026-01-01\s+0\s')
        self.assertNotIn('None', text)
        self.assertGreaterEqual(text.lower().count('не задано'), 2)
        self.assertEqual([], page.dialogs)

    def test_plan_copy_preview_save_only_and_correct_all(self):
        tariffs = self.make_page('tariffs')
        copied = self.open(tariffs, (self.plan.plan_id, 'plan'))
        self.fill(copied.entries['name'], 'Private copy')
        self.click(self.find_button(copied.window, 'Копіювати план'))
        self.assertEqual(2, len(self.workflow.list_plans()))
        editor = self.open(tariffs, (self.plan.plan_id, 'plan'))
        self.fill(editor.entries['effective_date'], '2026-01-01')
        for key, value in [('supply', '11'), ('drainage', '2'), ('subscription', '3')]:
            self.fill(editor.entries[key], value)
        self.click(self.find_button(editor.window, 'Попередній перегляд'))
        preview_text = self.rendered(editor.window)
        names = {household.household_id: household.name for household in self.workflow.list_households()}
        lines = preview_text.splitlines()
        first, second = (names[key] for key in (self.a, self.b))
        self.assertNotEqual(first, second)
        title = self.services[self.a].title
        for household in (first, second):
            self.assertIn(f'{household} · {title}', lines)
            self.assertIn(f'{household} · {title} · 2026-01', lines)
        for identity in (self.a, self.b, *(service.service_id for service in self.services.values())):
            self.assertNotIn(identity, preview_text)
        self.click(self.find_button(editor.window, 'Лише зберегти ставки'))
        self.assertEqual(Decimal('123'), self.periods.read(self.a, '2026-01').charges[0].calculated)
        self.store.create_service(
            self.a, 'water', title, '2026-03', self.accounts[self.a].account_id, self.plan.plan_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        editor = self.open(tariffs, (self.plan.plan_id, 'plan'))
        self.fill(editor.entries['effective_date'], '2026-01-01')
        for key, value in [('supply', '12'), ('drainage', '2'), ('subscription', '3')]:
            self.fill(editor.entries[key], value)
        self.click(self.find_button(editor.window, 'Попередній перегляд'))
        lines = self.rendered(editor.window).splitlines()
        same_named = [f'{first} · {title} №{number}' for number in (1, 2)]
        self.assertEqual(same_named, [line for line in lines if line in same_named])
        self.assertEqual(1, sum(f'{name} · 2026-01' in lines for name in same_named))
        self.click(self.find_button(editor.window, 'Скоригувати всі показані нарахування'))
        self.assertEqual(Decimal('143'), self.periods.read(self.a, '2026-01').charges[0].calculated)
        self.assertEqual(Decimal('101'), self.periods.read(self.b, '2026-01').charges[0].calculated)
    def test_mixed_resume_controls_submit_only_dormant_stream(self):
        context = self.workflow.context
        meters = {}
        for name, role in [('night', 'night'), ('dormant', 'day'), ('continuous', 'day')]:
            meters[name] = add_stream(self.workflow, (MeasurementChannel('main', role, 'кВт·год'),)).stream.stream_id
        plan = self.workflow.create_plan(context, 'electricity', 'Two channel plan', rates={key: (TariffRateDefinition('2026-02-01', Decimal('1')),) for key in ('night', 'day')})
        mixed = self.store.create_service(self.a, 'electricity', 'Mixed', '2026-02', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', meters['night'], 'main'), ('day', meters['dormant'], 'main')))
        self.store.create_service(self.a, 'electricity', 'Continuous', '2026-02', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', meters['night'], 'main'), ('day', meters['continuous'], 'main')))
        for stream in meters.values():
            self.workflow.submit_meter(self.workflow.meter_form(stream, 'install'), (ChannelValue('main', Decimal('100')),))
        services = self.make_page('services')
        self.now = datetime(2026, 3, 21)
        self.end_service(services, mixed.service_id, '2026-02', shared=True)
        period = self.workflow.period_form('2026-02')
        self.workflow.submit_period(period.submission({f.key: '110' for g in period.groups for f in g.fields if f.editable}))
        continuous = next(s for s in streams(self.workflow) if s.stream.stream_id == meters['night'])
        self.now = datetime(2026, 4, 21)
        resume = self.open(services, (mixed.service_id, 'resume'))
        self.submit(resume, month='2026-04')
        self.assertEqual({'month', (meters['dormant'], 'main')}, set(resume.entries))
        self.fill(resume.entries[(meters['dormant'], 'main')], '2')
        self.submit(resume)
        after = {s.stream.stream_id: s for s in streams(self.workflow)}
        self.assertEqual(continuous, after[meters['night']])
        self.assertEqual(2, len(after[meters['dormant']].episodes))
        self.assertEqual(Decimal('2'), after[meters['dormant']].episodes[-1].opening_values[0].value)

    def find_button(self, widget, caption):
        raise NotImplementedError

    def test_onboarding_real_controls_duplicates_cancel_validation_and_restart(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import db
        from adapters.onboarding_sqlite import SQLiteHouseholdInitialConfiguration
        from application.onboarding import HouseholdOnboardingWorkflow

        with TemporaryDirectory() as directory:
            target = Path(directory) / 'onboarding.sqlite'
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, now=datetime(2026, 2, 21)))
            completed, cancelled = [], []
            page = self.make_onboarding(workflow, lambda: completed.append(True), lambda: cancelled.append(True))
            self.click(page.cancel)
            self.assertEqual([True], cancelled)
            self.assertFalse(target.exists())
            self.click(page.complete)
            self.assertTrue(self.rendered(page.error))
            self.assertFalse(target.exists())
            self.fill(page.name, 'Native home')
            self.fill(page.address, 'Synthetic')
            self.fill(page.month, '2026-01')
            for title, present in [('Cold water', True), ('Hot water', False)]:
                self.click(page.add_buttons['water'])
                _key, title_entry, account, rates, openings, toggle, _box = page.rows[-1]
                self.fill(title_entry, title)
                self.fill(account, '123' if present else '')
                for key, value in [('supply', '10'), ('drainage', '2'), ('subscription', '3')]:
                    self.fill(rates[key], value)
                if present:
                    self.set_checked(toggle)
                    self.fill(openings['main'], '100')
            self.click(page.complete)
            self.assertEqual('', self.rendered(page.error))
            self.assertEqual([True], completed)
            restarted = build_desktop_workflow(db.connection_factory(target), clock=lambda: datetime(2026, 2, 21))
            assert restarted.context is not None
            self.assertEqual('household', restarted.context.workspace_kind)
            self.assertEqual({'Cold water', 'Hot water'}, {s.title for s in restarted.list_services()})
            self.assertEqual([0, 1], sorted(len(s.episodes) for s in streams(restarted)))
            with sqlite3.connect(target) as conn:
                for table in ('household_periods', 'household_charges', 'household_payments', 'household_adjustments'):
                    self.assertEqual(0, conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], table)

    def make_onboarding(self, workflow, on_complete, on_cancel):
        raise NotImplementedError

    def set_checked(self, control):
        raise NotImplementedError

    def test_duplicate_instances_render_outputs_after_restart(self):
        self.store.create_service(self.a, 'water', 'Hot water', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')))
        self.save(self.a, '2026-02', '120')
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 21))
        observation = self.observe_native_outputs('2026-02')
        for name in ('dashboard', 'history', 'details', 'report'):
            self.assertIn('Water', observation[name])
            self.assertIn('Hot water', observation[name])
        self.assertIn('246.00', observation['details'])
        self.assertEqual(['120', '120'], observation['copied'])
        workbook = observation['artifact'].workbook
        self.assertEqual(self.a, workbook['Про експорт']['B4'].value)
        # The selected range includes January 123 and February 246.
        self.assertEqual(123, workbook['Періоди']['B5'].value)
        self.assertEqual(246, workbook['Періоди']['B6'].value)

    def observe_native_outputs(self, period):
        raise NotImplementedError
