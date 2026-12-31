"""Native GTK provider gaps and pending final readings."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from adapters.sqlite_households import SQLiteHouseholds
from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import (
    MeterMetadata,
    ServiceChange,
    ServiceSetup,
)
from composition import (
    build_desktop_application,
    build_desktop_workflow,
)
from composition.gtk_application import UtilityTrackerApp
from composition.launch import WorkspaceLaunch
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import MeasurementBinding, MeterCapability
from core.metering import ChannelValue, MonthlyReading
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from db import connection_factory
from tests.gtk_household_controls import (
    GtkHouseholdControls,
    catalogue_menu_items,
    descendants,
)
from tests.household_records import streams
from tests.metering_store import MeterStore


class GtkHouseholdProviderGapTests(GtkHouseholdControls):
    def setUp(self):
        self.pages = []
        self.addCleanup(self.close_pages)

    @staticmethod
    def values(value):
        return (ChannelValue('1', Decimal(value)),)

    def provider_gap_fixture(self, *, late=False, cutoff_month='2026-02', replacement_month='2026-03'):
        database = Path(self.enterContext(TemporaryDirectory())) / 'gap.sqlite'
        now = [datetime(2026, 1, 21)]
        desktop = build_desktop_application(database=database, clock=lambda: now[0])
        workflow = desktop.workflows
        home = workflow.create_household(self.workspace(workflow), 'Оселя', None)
        other = workflow.create_household(self.workspace(workflow), 'Інша оселя', None)
        context = workflow.select_household(home.household_id)
        first = workflow.create_provider('Альфа').supplier_id
        second = workflow.create_provider('Бета').supplier_id
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(CatalogService('water', 'Вода')),
                                                     (first, second), ())
        accounts = {}
        for provider, key in ((first, 'old'), (second, 'new')):
            personal = workflow.create_supplier_account(context, provider, key)
            accounts[key] = workflow.create_account(context, key, personal.supplier_account_id).account_id
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                key, provider, 'water', key,
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', 'water:1',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('water:1', 'Обсяг', 'м³'),),
            ))
        stream = workflow.add_meter_installation(
            context, '2026-01', 'water', 1, MeterMetadata('Лічильник води', '', (), None), (Decimal(100),),
        ).snapshot.stream.stream_id
        source = MeterCapability(stream, '1', 'м³')
        service = workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home.household_id, first, accounts['old'], 'metered', '2026-01', 'water', plan_id='old',
            bindings=(MeasurementBinding('new', 'volume', 'water:1', '2026-01', (source,)),),
        )))
        cutoff = ProviderCutoff(first, 'water', cutoff_month)
        if not late:
            workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        storage = SQLiteHouseholds(connection_factory(database), desktop_clock=lambda: now[0])
        storage.commit_service(storage.prepare_service(ServiceChange(
            home.household_id, service.service_id, second, accounts['new'], 'metered', replacement_month, 'new',
            bindings=(MeasurementBinding(service.service_id, 'volume', 'water:1', replacement_month, (source,)),),
        )))
        return database, now, desktop, home, other, service, stream, first, second

    def save_native_absent_bill(self, workflow, month, service_id):
        from gtk_ui.billing_forms import GtkBilledForm
        from gtk_ui.period_form import GtkPeriodForm
        saved = []
        period = GtkPeriodForm(workflow.period_form(month), lambda command: saved.append(workflow.submit_period(command)), lambda: None)
        self.assertEqual({}, period._entries)
        self.click(period._save)
        self.assertEqual(1, len(saved), self.rendered(period.widget))
        billed = GtkBilledForm(workflow.billed_form(month, service_id), workflow.submit_billed, lambda: None)
        self.fill(billed._entry, '42')
        self.click(self.find_button(billed.widget, 'Зберегти'))

    def test_native_provider_switch_bills_absence_after_dormant_closure(self):
        database, now, desktop, home, _, service, stream, first, second = self.provider_gap_fixture(late=True)
        workflow = desktop.workflows
        original, = streams(workflow)
        now[0] = datetime(2026, 2, 1)
        meters = MeterStore(connection_factory(database))
        meters.save_monthly_reading(
            stream, original.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
            expected_revision=original.revision,
        )
        now[0] = datetime(2026, 1, 21)
        cutoff = ProviderCutoff(first, 'water', '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        closed, = streams(workflow)
        self.assertEqual(self.values('110'), closed.episodes[0].closing_values)
        now[0] = datetime(2026, 4, 21)
        self.save_native_absent_bill(workflow, '2026-03', service.service_id)
        with closing(connect(database)) as reopened:
            self.assertEqual((second, None, '42'), reopened.execute(
                'SELECT provider_id,calculated,billed FROM household_charges WHERE household_id=? AND month=?',
                (home.household_id, '2026-03'),
            ).fetchone())
            self.assertEqual(('2026-01', '2026-01'), reopened.execute(
                'SELECT last_active_month,dormant_after_month FROM household_stream_collection WHERE stream_id=?', (stream,),
            ).fetchone())
        self.assertEqual((closed,), streams(workflow))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('300'))
        reopened_stream, = streams(workflow)
        old, fresh = reopened_stream.episodes
        self.assertEqual(closed.episodes[0], old)
        self.assertEqual(('2026-04', self.values('300')), (fresh.opening.month, fresh.opening_values))

    def test_native_absent_bill_preserves_earlier_closed_final_reading(self):
        database, now, desktop, home, _, service, stream, _, second = self.provider_gap_fixture(
            cutoff_month='2026-03', replacement_month='2026-04',
        )
        workflow = desktop.workflows
        now[0] = datetime(2026, 3, 21)
        workflow.submit_meter(workflow.meter_form(stream, 'remove'), self.values('120'))
        now[0] = datetime(2026, 5, 21)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()

        def shortcuts():
            return [widget for widget in descendants(app.meters.view.widget)
                    if isinstance(widget, Gtk.Button) and widget.get_visible()
                    and widget.get_label() == 'Відкрити показники за 2026-02']

        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        self.save_native_absent_bill(workflow, '2026-04', service.service_id)
        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        self.click(shortcuts()[0])
        form = app.meters.view.dialogs[-1]
        self.assertEqual('2026-02-28', form.text('closure_date'))
        self.click(self.command(form, 'Перевірити'))
        self.assertEqual("", form.error.get_text())
        self.assertEqual(['closure_date'], list(form.entries))
        self.click(form.save)
        with closing(connect(database)) as reopened:
            final, absent = reopened.execute(
                'SELECT month,calculated,billed FROM household_charges WHERE household_id=? AND service_id=? ORDER BY month',
                (home.household_id, service.service_id),
            ).fetchall()
            self.assertEqual(('2026-02', Decimal('40'), None), (final[0], Decimal(final[1]), final[2]))
            self.assertEqual(('2026-04', None, '42'), absent)
            self.assertEqual((second,), reopened.execute(
                'SELECT provider_id FROM household_charges WHERE household_id=? AND month=?',
                (home.household_id, '2026-04'),
            ).fetchone())
        self.assertEqual(self.values('120'), streams(workflow)[0].episodes[0].closing_values)
        self.assertEqual([], shortcuts())

    def confirm_late_water_cutoff(self, app):
        self.click(app.sidebar['catalogue'])
        app.catalogue.view.widget.set_current_page(1)
        provider_tab = app.catalogue.view.pages['providers'].widget
        actions = list(catalogue_menu_items(provider_tab, 'Припинити пропозицію «Вода»'))
        self.assertEqual(2, len(actions))
        _, action = actions[0]
        self.click(action)
        dialog = next(w for w in getattr(Gtk.Window, 'list_toplevels')() if w.get_title() == 'Припинити пропозицію')
        self.addCleanup(dialog.destroy)
        caption = next(w for w in descendants(dialog) if isinstance(w, Gtk.Label)
                       and w.get_text() == 'Перший місяць без послуги (РРРР-ММ)')
        self.fill(caption.get_mnemonic_widget(), '2026-02')
        self.click(self.find_button(dialog, 'Перевірити'))
        self.assertIn('Оселя · Вода · з 2026-02', self.rendered(dialog))
        self.click(self.find_button(dialog, 'Підтвердити припинення'))

    def test_native_late_cutoff_bills_closed_final_month_with_successor(self):

        database, now, desktop, home, _, service, stream, first, _ = self.provider_gap_fixture(late=True)
        workflow = desktop.workflows
        original, = streams(workflow)
        now[0] = datetime(2026, 2, 1)
        meters = MeterStore(connection_factory(database))
        meters.save_monthly_reading(
            stream, original.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
            expected_revision=original.revision,
        )
        now[0] = datetime(2026, 4, 21)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.confirm_late_water_cutoff(app)
        self.assertEqual((ProviderCutoff(first, 'water', '2026-02'),), workflow.list_provider_cutoffs())
        app.refresh_meters()

        def shortcuts():
            return [widget for widget in descendants(app.meters.view.widget)
                    if isinstance(widget, Gtk.Button) and widget.get_visible()
                    and widget.get_label() == 'Відкрити показники за 2026-01']

        self.assertEqual(1, len(shortcuts()))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('300'))
        before, = streams(workflow)
        closed, successor = before.episodes
        self.assertEqual(self.values('110'), closed.closing_values)
        self.assertEqual('2026-03', successor.opening.month)
        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        self.click(shortcuts()[0])
        form = app.meters.view.dialogs[-1]
        self.assertEqual('2026-01-31', form.text('closure_date'))
        self.click(self.command(form, 'Перевірити'))
        self.assertEqual("", form.error.get_text())
        self.assertEqual(['closure_date'], list(form.entries))
        self.click(form.save)
        with closing(connect(database)) as reopened:
            row, = reopened.execute(
                'SELECT service_id,calculated FROM household_charges WHERE household_id=? AND month=?',
                (home.household_id, '2026-01'),
            ).fetchall()
        self.assertEqual((service.service_id, Decimal('20')), (row[0], Decimal(row[1])))
        self.assertEqual(before, meters.load_stream(stream))
        self.assertEqual([], shortcuts())

    def test_native_late_cutoff_keeps_exact_unsaved_final_month_available(self):
        database, now, desktop, home, _, service, stream, first, _ = self.provider_gap_fixture(late=True)
        workflow = desktop.workflows
        now[0] = datetime(2026, 4, 21)
        original, = streams(workflow)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.confirm_late_water_cutoff(app)
        self.assertEqual((ProviderCutoff(first, 'water', '2026-02'),), workflow.list_provider_cutoffs())
        self.assertEqual((original,), streams(workflow))
        app.refresh_meters()
        self.assertTrue(any(isinstance(widget, Gtk.Button) and widget.get_visible()
                            and widget.get_label() == 'Відкрити показники за 2026-01'
                            for widget in descendants(app.meters.view.widget)))
        with closing(connect(database)) as reopened:
            self.assertEqual([], reopened.execute(
                'SELECT * FROM household_charges WHERE household_id=? AND service_id=?', (home.household_id, service.service_id),
            ).fetchall())
            self.assertEqual([], reopened.execute(
                "SELECT closing_month FROM metering_episodes WHERE stream_id=? AND closing_month IS NOT NULL", (stream,),
            ).fetchall())

    def test_meters_opens_pending_final_month_before_separate_gap_installation(self):
        from gtk_ui.period_form import GtkPeriodForm

        database, now, desktop, home, other, service, stream, _, second = self.provider_gap_fixture()
        workflow = desktop.workflows
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.refresh_meters()
        caption = 'Відкрити показники за 2026-01'

        def shortcuts():
            return [widget for widget in descendants(app.meters.view.widget)
                    if isinstance(widget, Gtk.Button) and widget.get_visible() and widget.get_label() == caption]

        def persisted():
            with closing(connect(database)) as reopened:
                return tuple(tuple(reopened.execute(query)) for query in (
                    'SELECT * FROM household_archive_status',
                    'SELECT month,service_id FROM household_charges ORDER BY month,service_id',
                    'SELECT * FROM metering_episode_values ORDER BY rowid',
                    'SELECT * FROM metering_episodes ORDER BY rowid',
                ))

        self.assertEqual([], shortcuts())
        now[0] = datetime(2026, 2, 21)
        app.refresh_meters()
        february_shortcuts = len(shortcuts())
        now[0] = datetime(2026, 3, 21)
        app.refresh_meters()
        self.assertEqual(second, workflow.resolve_service(service.service_id, '2026-03').assignment.provider_id)
        self.assertEqual('2026-02', workflow.period_form().period)
        installed, = workflow.meter_installations(self.workspace(workflow))
        self.assertTrue(installed.installed)
        self.assertNotIn((installed.installation_id, 'opening'), app.meters.view.controls)
        self.assertEqual(1, len(shortcuts()), 'Active replacement must preserve the exact January Meters action')
        self.assertEqual(1, february_shortcuts)
        context = self.workspace(workflow)
        independent = workflow.add_meter_installation(
            context, '2026-03', 'water', 1, MeterMetadata('Окремий лічильник', '', (), None), (Decimal(200),),
        ).snapshot.stream.stream_id
        account = workflow.resolve_service(service.service_id, '2026-03').assignment.account_id
        workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home.household_id, second, account, 'metered', '2026-03', 'water',
            title='Окремий облік', plan_id='new',
            bindings=(MeasurementBinding('new', 'volume', 'water:1', '2026-03',
                                         (MeterCapability(independent, '1', 'м³'),)),),
        )))
        before = persisted()
        now[0] = datetime(2026, 4, 21)
        app.refresh_dashboard()
        dashboard = self.rendered(app.dashboard.widget)
        self.assertIn('Окремий облік: потрібні показники за 2026-03', dashboard)
        with self.subTest(surface='dashboard'):
            self.assertNotIn('Вода: потрібні показники', dashboard)
        with self.subTest(surface='ordinary form'):
            with patch('gtk_ui.actions.GtkPeriodForm', wraps=GtkPeriodForm) as ordinary_form:
                self.click(app.btn_readings)
            ordinary_form.assert_called_once()
            form = ordinary_form.call_args.args[0]
            self.assertEqual('2026-03', form.period)
            groups = {group.title: group for group in form.groups}
            blocked = groups['Вода']
            self.assertFalse(any(field.editable for field in blocked.fields))
            self.assertTrue(any(field.editable for field in groups['Окремий облік'].fields))
            hint = next(field.lock_reason for field in blocked.fields if field.lock_reason)
            self.assertIn('2026-01', hint)
            self.assertIn('«Лічильники»', hint)
            dialog, = (window for window in getattr(Gtk.Window, 'list_toplevels')()
                       if window.get_visible() and window.get_transient_for() == app.win)
            self.assertIn(hint, self.rendered(dialog))
            dialog.destroy()
        self.assertEqual(before, persisted())
        app.refresh_meters()
        page = app.meters.view
        removal = self.open(page, (installed.installation_id, 'remove'))
        self.fill(removal.entries['month'], '2026-03')
        self.fill(removal.entries['1'], '120')
        self.click(removal.save)
        self.assertIn('2026-01', removal.error.get_text())
        self.assertIn('показники', removal.error.get_text())
        removal.window.destroy()
        self.assertEqual(before, persisted())
        stale, = shortcuts()
        previous_dialogs = len(page.dialogs)
        self.choose(self.shell_selector(app), other.household_id)
        self.choose(self.shell_selector(app), home.household_id)
        self.click(stale)
        self.assertEqual(previous_dialogs, len(page.dialogs))
        self.assertEqual(before, persisted())
        current, = shortcuts()
        now[0] = datetime(2026, 1, 21)
        self.click(current)
        self.assertEqual(previous_dialogs, len(page.dialogs))
        self.assertEqual(before, persisted())
        now[0] = datetime(2026, 4, 21)
        self.click(current)
        form = page.dialogs[-1]
        self.assertEqual('2026-01-31', form.text('closure_date'))
        self.click(self.command(form, 'Перевірити'))
        self.assertEqual("", form.error.get_text())
        self.assertEqual(before, persisted())
        endpoint, = (entry for key, entry in form.entries.items() if key != 'closure_date')
        self.fill(endpoint, 'invalid')
        self.click(form.save)
        self.assertTrue(form.error.get_text())
        self.assertEqual('invalid', endpoint.get_text())
        self.assertEqual(before, persisted())
        self.fill(endpoint, '110')
        self.click(form.save)
        archive, charges, _, _ = persisted()
        self.assertEqual((), archive)
        self.assertEqual((('2026-01', service.service_id),), charges)
        reopened = build_desktop_workflow(database=database, clock=lambda: now[0])
        reopened.select_household(home.household_id)
        episode, = next(item.episodes for item in streams(reopened) if item.stream.stream_id == stream)
        self.assertEqual('2026-01', episode.closing.month if episode.closing else None)
        self.assertEqual(self.values('110'), episode.closing_values)
        self.assertEqual([], shortcuts())
        page = app.meters.view
        self.pages.append(page)
        installed, = (item for item in workflow.meter_installations(self.workspace(workflow))
                      if item.snapshot.stream.stream_id == stream)
        install = self.open(page, (installed.installation_id, 'opening'))
        self.assertIn('Місяць операції: 2026-03', self.rendered(install.box))
        self.fill(install.entries['1'], '300')
        self.click(install.save)
        _, replacement = next(item.episodes for item in streams(reopened) if item.stream.stream_id == stream)
        self.assertEqual('2026-03', replacement.opening.month)
        self.assertEqual(self.values('300'), replacement.opening_values)
        resumed, = (item for item in reopened.meter_installations(self.workspace(reopened))
                    if item.snapshot.stream.stream_id == stream)
        self.assertEqual(installed.installation_id, resumed.installation_id)
        history = self.open(page, (resumed.installation_id, 'history'))
        self.assertIn('2026-03', self.rendered(history.box))
        self.assertIn('2026-01', self.rendered(history.box))
        history.window.close()
        app.services.show_list()
        self.click(app.services.view.controls[service.service_id, 'open'])
        self.pages.append(app.services.view)
        stop = self.open(app.services.view, (service.service_id, 'cease'))
        self.fill(stop.entries['closure_date'], '2026-04-21')
        self.click(self.command(stop, 'Перевірити'))
        self.assertEqual('', stop.error.get_text())
        self.assertIn('Вода', self.rendered(stop.box))
        endpoint, = (entry for key, entry in stop.entries.items() if key != 'closure_date')
        self.fill(endpoint, '310')
        self.click(stop.save)
        self.assertFalse(stop.window.get_visible())
        self.assertFalse(reopened.resolve_service(service.service_id, '2026-05').activity.active)
        self.assertEqual((('2026-01', service.service_id), ('2026-04', service.service_id)), persisted()[1])
