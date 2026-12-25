"""Toolkit-neutral real-control scenarios for the accepted household destinations.

Native harnesses supply make_page(kind), click(control), choose(control,key),
fill(entry,value), rendered(widget), and close_pages(). Editors expose entries,
choices, and save; page controls are keyed by stable application identities.
"""
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import ServiceSetup
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.metering import ChannelValue, MeasurementChannel
from core.service_catalogue import CatalogService, ServiceTariffPlan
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

    def exercise_native_financial_recovery(self, open_form, errors, *, account_editor=None):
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
        paid, = self.workflow.account_payments(self.workflow.context, account)
        self.assertEqual(Decimal('25'), paid.amount)
        accounts = self.make_page('accounts') if account_editor is None else None
        adjustment_caption = ('Зберегти коригування' if account_editor else
                              'Скоригувати баланс (знак суми визначає напрям)')

        def open_account_editor():
            if account_editor:
                return account_editor('adjustment')
            editor = self.open(accounts, account)
            self.submit(editor, month='2026-01')
            return editor

        def rejected_adjustment(editor, caption, reason):
            self.fill(editor.entries['reason'], reason)
            before = self.native_facts()
            self.click(self.find_button(editor.window if account_editor else editor.box, caption))
            self.assertTrue(self.rendered(editor.error))
            self.assertEqual(reason, self.entry_text(editor.entries['reason']))
            self.assertEqual(before, self.native_facts())

        payment_reversal = account_editor(('payment', paid.fact_id, 'reverse')) if account_editor else open_account_editor()
        payment_reversal_caption = 'Скасувати операцію' if account_editor else f'Скасувати {paid.fact_id}'
        rejected_adjustment(payment_reversal, payment_reversal_caption, '')
        balance('-98')
        self.fill(payment_reversal.entries['reason'], 'Duplicate')
        self.click(self.find_button(
            payment_reversal.window if account_editor else payment_reversal.box, payment_reversal_caption,
        ))
        balance('-123')
        adjustment = open_account_editor()
        self.fill(adjustment.entries['amount'], '10')
        rejected_adjustment(adjustment, adjustment_caption, '')
        self.assertEqual('10', self.entry_text(adjustment.entries['amount']))
        self.assertEqual('2026-01', self.entry_text(adjustment.entries['month']))
        self.fill(adjustment.entries['reason'], 'Opening credit')
        self.click(self.find_button(adjustment.window if account_editor else adjustment.box, adjustment_caption))
        balance('-113')
        fact, = self.workflow.account_adjustments(self.workflow.context, account)
        reversal_caption = 'Скасувати операцію' if account_editor else f'Скасувати {fact.fact_id}'
        reversal = account_editor(('adjustment', fact.fact_id, 'reverse')) if account_editor else open_account_editor()
        rejected_adjustment(reversal, reversal_caption, '')
        balance('-113')
        self.fill(reversal.entries['reason'], 'Correction')
        self.click(self.find_button(reversal.window if account_editor else reversal.box, reversal_caption))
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
        adjustment = open_account_editor()
        self.conn.execute('UPDATE household_accounts SET revision=revision+1 WHERE account_id=?', (account,))
        self.conn.commit()
        self.fill(adjustment.entries['amount'], '10')
        rejected_adjustment(adjustment, adjustment_caption, 'Opening credit')
        fresh = open_account_editor()
        self.fill(fresh.entries['amount'], '10')
        self.fill(fresh.entries['reason'], 'Opening credit')
        self.click(self.find_button(fresh.window if account_editor else fresh.box, adjustment_caption))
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

    def test_quantity_plan_cannot_create_new_household_service(self):
        from core.households import HouseholdError

        plan = self.workflow.create_plan(self.workflow.context, 'gas_dist', 'Legacy quantity')
        with self.assertRaisesRegex(HouseholdError, 'Quantity configuration requires replacement'):
            self.workflow.create_service(
                self.workflow.context, 'gas_dist', 'Quantity', '2026-02',
                self.accounts[self.a].account_id, plan.plan_id,
            )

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

    def test_shell_creation_selection_and_stale_service_creation(self):
        shell = self.make_page('shell')
        new = self.open(shell, 'new')
        self.submit(new, name='C', address='Synthetic')
        created = next(h for h in self.workflow.list_households() if h.name == 'C')
        assert self.workflow.context is not None
        self.assertEqual(self.a, self.workflow.context.household_id)
        services = self.make_page('services')
        retained = self.open(services, 'new')
        self.choose(retained.choices['preset'], 'water')
        self.choose(retained.choices['account'], self.accounts[self.a].account_id)
        self.choose(retained.choices['plan'], self.plan.plan_id)
        self.fill(retained.entries['title'], 'Stale')
        self.fill(retained.entries['month'], '2026-02')
        self.click(retained.save)
        self.choose(shell.selector, created.household_id)
        assert self.workflow.context is not None
        self.assertEqual(created.household_id, self.workflow.context.household_id)
        self.click(retained.save)
        self.assertTrue(self.rendered(retained.error))
        self.assertEqual((), self.workflow.list_services())
        self.choose(shell.selector, self.a)
        self.assertEqual(self.a, self.workflow.context.household_id)

    def test_duplicate_service_stream_binding_install_remove_and_history(self):
        services = self.make_page('services')
        editor = self.open(services, 'new')
        self.choose(editor.choices['preset'], 'water')
        self.choose(editor.choices['account'], self.accounts[self.a].account_id)
        self.choose(editor.choices['plan'], self.plan.plan_id)
        self.submit(editor, title='Hot water', month='2026-02')
        self.submit(editor)
        hot = next(s for s in self.workflow.list_services() if s.title == 'Hot water')
        self.assertNotEqual(self.services[self.a].service_id, hot.service_id)
        meters = self.make_page('meters')
        self.choose(meters.services, hot.service_id)
        before = {s.stream.stream_id for s in self.workflow.list_streams()}
        self.click(meters.controls['create'])
        stream_id = next(s.stream.stream_id for s in self.workflow.list_streams() if s.stream.stream_id not in before)
        self.choose(meters.services, hot.service_id)
        binding = self.open(meters, 'binding')
        # Both water components explicitly select the same new stream.
        choices = [(s.stream.stream_id, c.channel_id) for s in meters.screen.streams for c in s.stream.channels if c.unit == 'м³' and c.role == 'main']
        index = str(choices.index((stream_id, 'main')))
        for key in ('supply', 'drainage'):
            self.choose(binding.choices[key], index)
        self.submit(binding)
        resolved = self.workflow.resolve_service(hot.service_id, '2026-02')
        self.assertEqual({stream_id}, {b.stream_id for b in resolved.bindings})
        self.choose(meters.streams, stream_id)
        self.click(meters.controls['absent'])
        self.assertIn('Лічильника немає', self.rendered(meters.state))
        install = self.open(meters, 'install')
        self.assertIn('2026-02', self.rendered(install.box))
        self.submit(install, main='5')
        self.choose(meters.streams, stream_id)
        self.assertIn('5', self.rendered(meters.history))
        remove = self.open(meters, 'remove')
        self.submit(remove, main='8')
        self.choose(meters.streams, stream_id)
        self.assertIn('8', self.rendered(meters.history))
        self.assertIn('Лічильника немає', self.rendered(meters.state))
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM metering_activations').fetchone()[0])

    def end_service(self, page, service_id, month, *, shared=False):
        editor = self.open(page, (service_id, 'disable'))
        self.submit(editor, month=month)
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
        snapshots = self.workflow.list_streams()
        snapshot = next(s for s in snapshots if s.stream.stream_id == 'a')
        self.assertEqual(2, len(snapshot.episodes))
        self.assertEqual(Decimal('5'), snapshot.episodes[-1].opening_values[0].value)
        history = self.open(page, (service_id, 'history'))
        self.assertIn('2026-04', self.rendered(history.box))
        # Shared active consumer means no independent gap episode is needed.
        shared = self.workflow.create_service(self.workflow.context, 'water', 'Shared consumer', '2026-04', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')))
        page.refresh()
        self.now = datetime(2026, 5, 21)
        self.end_service(page, shared.service_id, '2026-04', shared=True)
        self.now = datetime(2026, 6, 21)
        resume = self.open(page, (shared.service_id, 'resume'))
        self.submit(resume, month='2026-06')
        self.assertEqual({'month'}, set(resume.entries))
        self.submit(resume)
        self.assertEqual(2, len(next(s for s in self.workflow.list_streams() if s.stream.stream_id == 'a').episodes))

    def test_account_assignment_old_account_payment_adjustment_reversals(self):
        accounts = self.make_page('accounts')
        supplier = self.open(accounts, 'supplier')
        self.submit(supplier, name='Replacement supplier')
        supplier_id = next(s.supplier_id for s in self.workflow.list_suppliers() if s.name == 'Replacement supplier')
        external = self.open(accounts, 'supplier_account')
        self.choose(external.choices['supplier'], supplier_id)
        self.submit(external, number='999')
        supplier_account = next(a for a in self.workflow.list_supplier_accounts() if a.account_number == '999')
        account = self.open(accounts, 'account')
        self.choose(account.choices['supplier_account'], supplier_account.supplier_account_id)
        self.submit(account, title='Replacement account')
        new = next(a for a in self.workflow.list_accounts() if a.title == 'Replacement account')
        # A plan without a supplier permits independently selected payment roles.
        plan = self.workflow.create_plan(self.workflow.context, 'water', 'Independent')
        services = self.make_page('services')
        self.now = datetime(2026, 3, 21)
        assignment = self.open(services, (self.services[self.a].service_id, 'assignment'))
        self.submit(assignment, month='2026-03')
        self.choose(assignment.choices['account'], new.account_id)
        self.choose(assignment.choices['plan'], plan.plan_id)
        self.choose(assignment.choices['submission'], supplier_account.supplier_account_id)
        self.submit(assignment)
        self.assertEqual(new.account_id, self.workflow.resolve_service(self.services[self.a].service_id, '2026-03').assignment.account_id)
        old = self.accounts[self.a].account_id
        editor = self.open(accounts, old)
        self.submit(editor, month='2026-01')
        self.fill(editor.entries['amount'], '50')
        self.fill(editor.entries['date'], '2026-02-21')
        self.click(self.find_button(editor.box, 'Оплатити рахунок'))
        self.assertEqual(Decimal('-73'), self.workflow.account_settlement(old).balance)
        editor = self.open(accounts, old)
        self.submit(editor, month='2026-01')
        payment = self.workflow.account_payments(self.workflow.context, old)[0]
        self.fill(editor.entries['reason'], 'Duplicate')
        self.click(self.find_button(editor.box, f'Скасувати {payment.fact_id}'))
        self.assertEqual(Decimal('-123'), self.workflow.account_settlement(old).balance)
        editor = self.open(accounts, old)
        self.submit(editor, month='2026-01')
        self.fill(editor.entries['amount'], '10')
        self.fill(editor.entries['reason'], 'Opening credit')
        self.click(self.find_button(editor.box, 'Скоригувати баланс (знак суми визначає напрям)'))
        self.assertEqual(Decimal('-113'), self.workflow.account_settlement(old).balance)
        editor = self.open(accounts, old)
        self.submit(editor, month='2026-01')
        adjustment = self.workflow.account_adjustments(self.workflow.context, old)[0]
        self.fill(editor.entries['reason'], 'Correction')
        self.click(self.find_button(editor.box, f'Скасувати {adjustment.fact_id}'))
        self.assertEqual(Decimal('-123'), self.workflow.account_settlement(old).balance)
        self.assertEqual(Decimal('0'), self.workflow.account_settlement(new.account_id).balance)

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
        self.assertRegex(text, r'2026-01-01[^\n;]*\b0\b')
        self.assertNotIn('None', text)
        self.assertGreaterEqual(text.lower().count('не задано'), 2)
        self.assertEqual([], page.dialogs)

    def test_meter_labels_hide_opaque_ids_and_keep_binding_and_action_keys(self):
        from core.metering import MeasurementStream

        stream_id = 'opaque-stream-f19'
        self.meters.create_stream(MeasurementStream(stream_id, self.a, (
            MeasurementChannel('opaque-channel-a', 'main', 'м³'),
            MeasurementChannel('opaque-channel-b', 'main', 'м³'),
        )))
        service = self.store.create_service(self.a, 'water', 'Second water', '2026-01',
            self.accounts[self.a].account_id, self.plan.plan_id,
            bindings=(('supply', stream_id, 'opaque-channel-a'), ('drainage', stream_id, 'opaque-channel-a')))
        def values(value):
            return tuple(ChannelValue(channel, Decimal(value)) for channel in ('opaque-channel-a', 'opaque-channel-b'))
        snapshot = self.meters.meters.install(stream_id, 'opaque-episode-first', '2026-01', values('5'), expected_revision=0)
        snapshot = self.meters.meters.remove(stream_id, 'opaque-episode-first', '2026-01', values('8'), expected_revision=snapshot.revision)
        self.meters.meters.install(stream_id, 'opaque-episode-second', '2026-02', values('10'), expected_revision=snapshot.revision)
        page = self.make_page('meters')
        self.choose(page.services, service.service_id)
        self.choose(page.streams, stream_id)
        binding = self.open(page, 'binding')
        labels = self.choice_labels(page.services) + self.choice_labels(page.streams)
        for control in binding.choices.values():
            labels += self.choice_labels(control)
        text = self.rendered(page.widget) + '\n' + self.rendered(binding.box) + '\n' + '\n'.join(labels)
        for identity in (self.a, service.service_id, stream_id, 'opaque-channel-a', 'opaque-channel-b', 'opaque-episode-first', 'opaque-episode-second'):
            with self.subTest(identity=identity):
                self.assertNotIn(identity, text)
        with self.subTest(surface='human meter labels'):
            self.assertIn('Оселя: A', text)
            self.assertIn('Second water', text)
            self.assertIn('м³', text)
            history = self.rendered(page.history)
            for value in ('2026-01', '2026-02', '5', '8', '10', 'м³'):
                self.assertIn(value, history)
            stream_labels = self.choice_labels(page.streams)
            self.assertEqual(2, len(set(stream_labels)))
        options = [(s.stream.stream_id, c.channel_id) for s in page.screen.streams for c in s.stream.channels if c.unit == 'м³' and c.role == 'main']
        chosen = str(options.index((stream_id, 'opaque-channel-b')))
        for key in ('supply', 'drainage'):
            self.choose(binding.choices[key], chosen)
        self.submit(binding)
        resolved = self.workflow.resolve_service(service.service_id, '2026-02')
        self.assertEqual({(stream_id, 'opaque-channel-b')}, {(b.stream_id, b.channel_id) for b in resolved.bindings})
        self.choose(page.streams, stream_id)
        remove = self.open(page, 'remove')
        self.submit(remove, **{'opaque-channel-a': '12', 'opaque-channel-b': '13'})
        streams = {s.stream.stream_id: s for s in self.workflow.list_streams()}
        self.assertEqual(2, len(streams[stream_id].episodes))
        closing = streams[stream_id].episodes[-1].closing
        assert closing is not None
        self.assertEqual('2026-02', closing.month)
        self.assertIsNone(streams['a'].episodes[-1].closing)

    def test_plan_copy_preview_save_only_and_correct_all(self):
        tariffs = self.make_page('tariffs')
        copied = self.open(tariffs, self.plan.plan_id)
        self.fill(copied.entries['name'], 'Private copy')
        self.click(self.find_button(copied.box, 'Копіювати план'))
        self.assertEqual(2, len(self.workflow.list_plans()))
        editor = self.open(tariffs, self.plan.plan_id)
        self.fill(editor.entries['effective_date'], '2026-01-01')
        for key, value in [('supply', '11'), ('drainage', '2'), ('subscription', '3')]:
            self.fill(editor.entries[key], value)
        self.click(self.find_button(editor.box, 'Попередній перегляд'))
        preview_text = self.rendered(editor.box)
        self.assertIn(self.a, preview_text)
        self.assertIn(self.b, preview_text)
        self.click(self.find_button(editor.box, 'Лише зберегти ставки'))
        self.assertEqual(Decimal('123'), self.periods.read(self.a, '2026-01').charges[0].calculated)
        editor = self.open(tariffs, self.plan.plan_id)
        self.fill(editor.entries['effective_date'], '2026-01-01')
        for key, value in [('supply', '12'), ('drainage', '2'), ('subscription', '3')]:
            self.fill(editor.entries[key], value)
        self.click(self.find_button(editor.box, 'Попередній перегляд'))
        self.click(self.find_button(editor.box, 'Скоригувати всі показані нарахування'))
        self.assertEqual(Decimal('143'), self.periods.read(self.a, '2026-01').charges[0].calculated)
        self.assertEqual(Decimal('101'), self.periods.read(self.b, '2026-01').charges[0].calculated)
    def test_retained_configuration_and_meter_forms_reject_selection_change(self):
        self.now = datetime(2026, 4, 21)
        services = self.make_page('services')
        service_id = self.services[self.a].service_id
        assignment = self.open(services, (service_id, 'assignment'))
        self.submit(assignment, month='2026-03')
        resume = self.open(services, (service_id, 'resume'))
        self.submit(resume, month='2026-04')
        for key in resume.entries:
            if key != 'month':
                self.fill(resume.entries[key], '120')
        defaults = self.open(services, (service_id, 'defaults'))
        meters = self.make_page('meters')
        binding = self.open(meters, 'binding')
        meter = self.open(meters, 'remove')
        self.fill(meter.entries['main'], '120')
        tariffs = self.make_page('tariffs')
        plan = self.open(tariffs, self.plan.plan_id)
        self.fill(plan.entries['effective_date'], '2026-01-01')
        for key, value in [('supply', '11'), ('drainage', '2'), ('subscription', '3')]:
            self.fill(plan.entries[key], value)
        self.workflow.select_household(self.b)
        for editor in (assignment, resume, defaults, binding, meter, plan):
            self.click(editor.save)
            self.assertTrue(self.rendered(editor.error))
            self.assertTrue('changed' in self.rendered(editor.error) or 'змінився' in self.rendered(editor.error))
        self.assertEqual(Decimal('123'), self.periods.read(self.a, '2026-01').charges[0].calculated)
        self.assertEqual(Decimal('87'), self.periods.read(self.b, '2026-01').charges[0].calculated)

    def test_mixed_resume_controls_submit_only_dormant_stream(self):
        context = self.workflow.context
        streams = {}
        for name, role in [('night', 'night'), ('dormant', 'day'), ('continuous', 'day')]:
            streams[name] = self.workflow.create_stream(context, (MeasurementChannel('main', role, 'кВт·год'),)).stream.stream_id
        plan = self.workflow.create_plan(context, 'electricity', 'Two channel plan', rates={key: (TariffRateDefinition('2026-02-01', Decimal('1')),) for key in ('night', 'day')})
        mixed = self.workflow.create_service(context, 'electricity', 'Mixed', '2026-02', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', streams['night'], 'main'), ('day', streams['dormant'], 'main')))
        self.workflow.create_service(context, 'electricity', 'Continuous', '2026-02', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', streams['night'], 'main'), ('day', streams['continuous'], 'main')))
        for stream in streams.values():
            self.workflow.submit_meter(self.workflow.meter_form(stream, 'install'), (ChannelValue('main', Decimal('100')),))
        services = self.make_page('services')
        self.now = datetime(2026, 3, 21)
        self.end_service(services, mixed.service_id, '2026-02', shared=True)
        period = self.workflow.period_form('2026-02')
        self.workflow.submit_period(period.submission({f.key: '110' for g in period.groups for f in g.fields if f.editable}))
        continuous = next(s for s in self.workflow.list_streams() if s.stream.stream_id == streams['night'])
        self.now = datetime(2026, 4, 21)
        resume = self.open(services, (mixed.service_id, 'resume'))
        self.submit(resume, month='2026-04')
        self.assertEqual({'month', (streams['dormant'], 'main')}, set(resume.entries))
        self.fill(resume.entries[(streams['dormant'], 'main')], '2')
        self.submit(resume)
        after = {s.stream.stream_id: s for s in self.workflow.list_streams()}
        self.assertEqual(continuous, after[streams['night']])
        self.assertEqual(2, len(after[streams['dormant']].episodes))
        self.assertEqual(Decimal('2'), after[streams['dormant']].episodes[-1].opening_values[0].value)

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
            self.assertEqual([0, 1], sorted(len(s.episodes) for s in restarted.list_streams()))
            with sqlite3.connect(target) as conn:
                for table in ('household_periods', 'household_charges', 'household_payments', 'household_adjustments'):
                    self.assertEqual(0, conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0], table)

    def make_onboarding(self, workflow, on_complete, on_cancel):
        raise NotImplementedError

    def set_checked(self, control):
        raise NotImplementedError

    def test_duplicate_instances_render_outputs_after_restart(self):
        self.workflow.create_service(self.workflow.context, 'water', 'Hot water', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')))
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
