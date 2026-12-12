"""GTK household controls run against the actual shared workflow and adapters."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_metering import SQLiteMetering
from app_gtk import UtilityTrackerApp
from application.composition import (
    DesktopApplication,
    build_desktop_application,
    build_desktop_workflow,
)
from application.desktop_interfaces import DesktopWorkflows
from application.household_storage import (
    CatalogServiceCommand,
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.metering import MeasurementChannel, MonthlyReading
from core.utility_configuration import (
    CatalogService,
    MeasurementBinding,
    MeterCapability,
    ProviderCutoff,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from db import connection_factory
from tests.parity import household_cases
from ui.form_style import FormFeedback
from ui.households import (
    GtkHouseholdAccounts,
    GtkHouseholdMeters,
    GtkHouseholdServices,
    GtkHouseholdShell,
)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


class GtkHouseholdConformanceTests(household_cases.HouseholdCases):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    @staticmethod
    def drain():
        while GLib.MainContext.default().iteration(False):
            pass

    def make_page(self, kind):
        if kind == 'tariffs':
            return self.open_shared_plans(self.build_test_shell())
        constructors = {'shell': GtkHouseholdShell, 'services': GtkHouseholdServices,
                        'accounts': GtkHouseholdAccounts, 'meters': GtkHouseholdMeters}
        page = constructors[kind](cast(DesktopWorkflows, self.workflow), lambda: None)
        page.refresh()
        self.pages.append(page)
        return page

    def build_test_shell(self):
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        return app

    @staticmethod
    def catalogue_button(root, caption):
        return next(w for w in descendants(root) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def open_catalogue_editor(self, catalogue, root, caption):
        editors = []
        create_editor = catalogue._editor

        def capture(*args):
            editor = create_editor(*args)
            editors.append(editor)
            return editor

        with patch.object(catalogue, '_editor', side_effect=capture):
            self.click(self.catalogue_button(root, caption))
        editor, = editors
        self.addCleanup(editor.window.destroy)
        return editor

    def open_shared_plans(self, app):
        self.click(app.btn_catalogue)
        app.catalogue.widget.set_current_page(2)
        host = app.catalogue.pages['tariffs']
        self.click(self.catalogue_button(host, 'Спільні тарифні плани'))
        return SimpleNamespace(widget=host, catalogue=app.catalogue, dialogs=[])

    def open(self, page, key):
        if not hasattr(page, 'catalogue'):
            return super().open(page, key)
        if key == 'new':
            root, caption = page.widget, 'Новий план'
        else:
            from ui.form_style import FormSection
            plan = next(item for item in self.workflow.list_plans() if item.plan_id == key)
            root = next(group for group in descendants(page.widget) if isinstance(group, FormSection)
                        and any(isinstance(item, Gtk.Label) and item.get_text() == plan.name
                                for item in descendants(group)))
            caption = 'Редагувати / копіювати'
        editor = self.open_catalogue_editor(page.catalogue, root, caption)
        page.dialogs.append(editor)
        return editor

    def assert_single_catalogue_route(self, app):
        sidebar = app.btn_catalogue.get_parent()
        titles = [widget.get_text() for widget in descendants(sidebar) if isinstance(widget, Gtk.Label)]
        self.assertEqual(1, titles.count('Послуги й тарифи'))
        self.assertNotIn('Тарифи', titles)
        self.assertNotIn('Постачальники', titles)
        self.assertIsNone(app.stack.get_child_by_name('tariffs'))
        self.assertIsNone(app.stack.get_child_by_name('providers'))

    @staticmethod
    def workspace(workflows):
        context = workflows.context
        assert context is not None
        return context

    @staticmethod
    def shell_selector(app):
        selector = app.household_shell.selector
        assert selector is not None
        return selector

    def test_preset_meter_controls_with_canonical_records(self):
        canonical = self.canonical_fixed_service()
        legacy = self.services[self.a].service_id
        meters = self.make_page('meters')
        self.assertFalse(meters.services.set_selected_key(canonical.service_id))
        self.choose(meters.services, legacy)
        self.assertTrue(meters.controls['create'].get_sensitive())
        self.open(meters, 'binding')
        self.assertTrue(meters.controls['remove'].get_sensitive())
        self.open(meters, 'remove')

    def test_manage_households_from_zero_through_archived_only_to_zero(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'initialized.sqlite'
            SQLiteCatalogueInitialConfiguration(database).complete()
            desktop = build_desktop_application(database=database)
            with patch.object(UtilityTrackerApp, 'install_system_icon'):
                app = UtilityTrackerApp(desktop=desktop, database=database)
            app.win = Gtk.Window()
            self.addCleanup(app.win.destroy)
            app.build_ui()
            page = app.household_management

            self.assertIsNone(app.household_shell.selector)
            self.assertTrue(app.btn_dash.get_sensitive())
            self.assertTrue(app.btn_catalogue.get_sensitive())
            self.assert_single_catalogue_route(app)
            for control in (app.btn_hist, app.btn_accs, app.btn_meters,
                            app.btn_services, app.btn_readings):
                self.assertFalse(control.get_sensitive())
            self.assertTrue(app.dashboard_warning.get_visible())
            self.assertIn('Осель не знайдено', app.dashboard_warning.get_label())
            self.assertEqual(Gtk.Align.FILL, app.household_shell.controls['new'].get_halign())
            with patch.object(desktop.workflows, 'period_form') as period_form:
                app.show_readings_entry_dialog()
                period_form.assert_not_called()
            self.click(app.household_shell.controls['new'])
            first = page.dialogs[-1]
            first.entries['name'].set_text('Однакова назва')
            first.entries['address'].set_text('Вулиця 1')
            self.click(first.save)
            first_id = self.workspace(desktop.workflows).household_id
            self.assertIsNotNone(first_id)
            self.assertFalse(app.dashboard_warning.get_visible())
            self.assertTrue(app.btn_readings.get_sensitive())
            app.switch_tab('services')
            self.assertEqual('Додати послугу', app.services.controls['new'].get_label())
            with self.assertRaisesRegex(ValueError, 'недоступне'):
                app.services.new()
            app.switch_tab('meters')
            self.assertNotIn('create', app.meters.controls)
            self.assertNotIn('binding', app.meters.controls)
            self.assertEqual(first_id, self.shell_selector(app).get_selected_key())
            selector = self.shell_selector(app)
            self.assertEqual(('', 'Керування оселями'), tuple(
                selector.get_model().get_string(index)
                for index in range(selector.get_model().get_n_items() - 2, selector.get_model().get_n_items())
            ))
            selector.set_selected(selector.get_model().get_n_items() - 2)
            self.assertEqual(first_id, selector.get_selected_key())
            old_context = desktop.workflows.context
            prior_form = desktop.workflows.period_form()

            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)
            self.pages.append(page)
            self.assertEqual('household-management', app.stack.get_visible_child_name())
            self.assertNotEqual(old_context, desktop.workflows.context)
            self.assertEqual(first_id, self.workspace(desktop.workflows).household_id)
            for button in (app.btn_dash, app.btn_hist, app.btn_accs,
                           app.btn_meters, app.btn_services, app.btn_readings):
                self.assertFalse(button.get_sensitive())
            self.assertTrue(app.btn_catalogue.get_sensitive())
            for route in ('dashboard', 'history', 'accounts', 'meters', 'services', 'details'):
                app.switch_tab(route)
                self.assertEqual('household-management', app.stack.get_visible_child_name())
            with patch.object(app, 'show_error_dialog'):
                self.assertFalse(app._validate_retained_context(prior_form.context))
            self.click(app.btn_catalogue)
            self.assertEqual('catalogue', app.stack.get_visible_child_name())
            selected_item = self.shell_selector(app).get_selected_item()
            self.assertIsNotNone(selected_item)
            self.assertEqual('Оберіть оселю', selected_item.get_string())
            self.assertFalse(app.btn_services.get_sensitive())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)
            self.assertEqual('household-management', app.stack.get_visible_child_name())

            self.click(app.btn_settings)
            self.assertEqual('settings', app.stack.get_visible_child_name())
            self.assertEqual('Оберіть оселю', self.shell_selector(app).get_selected_item().get_string())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)
            self.assertEqual('household-management', app.stack.get_visible_child_name())

            second = self.open(page, 'new')
            second.entries['name'].set_text('Однакова назва')
            self.click(second.save)
            second_id, = [row.household_id for row in desktop.workflows.list_households() if row.household_id != first_id]
            self.assertEqual(first_id, self.workspace(desktop.workflows).household_id)
            self.choose(app.household_shell.selector, second_id)
            self.assertTrue(app.btn_readings.get_sensitive())
            self.assertEqual(second_id, self.workspace(desktop.workflows).household_id)
            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)

            for household_id in (first_id, second_id):
                self.click(self.open(page, (household_id, 'archive')).save)
            self.assertEqual((), desktop.workflows.list_households())
            self.assertIsNotNone(app.household_shell.selector)
            self.assertEqual(GtkHouseholdShell.MANAGEMENT, self.shell_selector(app).get_selected_key())
            self.assertIsNone(self.workspace(desktop.workflows).household_id)
            self.assertEqual('household-management', app.stack.get_visible_child_name())
            self.assertTrue(app.btn_dash.get_sensitive())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.click(app.btn_dash)
            self.assertTrue(app.dashboard_warning.get_visible())
            self.assertEqual('dashboard', app.stack.get_visible_child_name())
            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)
            self.click(page.controls[(first_id, 'restore')])
            self.choose(app.household_shell.selector, first_id)
            self.assertTrue(app.btn_hist.get_sensitive())
            self.assertFalse(self.shell_selector(app).set_selected_key(''))
            self.choose(app.household_shell.selector, GtkHouseholdShell.MANAGEMENT)

            cancelled = self.open(page, (first_id, 'delete'))
            cancelled.window.destroy()
            self.assertEqual(2, len(desktop.workflows.list_household_management()))
            for household_id in (second_id, first_id):
                self.click(self.open(page, (household_id, 'delete')).save)
            self.assertEqual((), desktop.workflows.list_household_management())
            self.assertIsNone(app.household_shell.selector)
            self.assertEqual('Додати оселю', app.household_shell.controls['new'].get_label())
            self.click(app.btn_dash)
            self.assertTrue(app.dashboard_warning.get_visible())
            self.assertFalse(app.btn_readings.get_sensitive())

    def open_services_from_shell(self):
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.click(app.btn_services)
        self.assertEqual('services', app.stack.get_visible_child_name())
        self.pages.append(app.services)
        return app

    def test_native_cutoff_dashboard_retains_household_service_and_first_editable_month(self):
        workflow = self.workflow
        self.canonical_fixed_service()
        provider, = [p for p in workflow.list_suppliers() if p.name == 'Canonical provider']
        alternate = workflow.create_provider('Альтернативний постачальник')
        service, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(service, service.revision), (alternate.supplier_id,), (),
        )
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('other', 'Інша пропозиція')), (provider.supplier_id,), (),
        )
        plan, = workflow.list_service_tariff_plans(provider.supplier_id)
        workflow.create_service_tariff_plan(replace(plan, plan_id='alternate', provider_id=alternate.supplier_id))
        workflow.create_service_tariff_plan(replace(plan, plan_id='unaffected', catalog_service_id='other'))
        home = self.store.create_household('Оселя без збережених періодів').household_id
        context = workflow.select_household(home)
        accounts = {}
        for supplier in (provider, alternate):
            personal = workflow.create_supplier_account(context, supplier.supplier_id, supplier.name)
            accounts[supplier.supplier_id] = workflow.create_account(context, supplier.name, personal.supplier_account_id)
        draft_accounts = {
            supplier.supplier_id: workflow.create_account(
                context, 'Додатковий рахунок', workflow.create_supplier_account(
                    context, supplier.supplier_id, 'Додатковий особовий рахунок',
                ).supplier_account_id,
            ).account_id
            for supplier in (provider, alternate)
        }
        affected, unaffected = (
            workflow.commit_service(workflow.prepare_service(ServiceSetup(
                home, provider.supplier_id, accounts[provider.supplier_id].account_id,
                'fixed', '2026-02', service_id, plan_id=plan_id,
            )))
            for service_id, plan_id in (('canonical', 'canonical-plan'), ('other', 'unaffected'))
        )
        app = self.open_services_from_shell()
        self.click(app.btn_catalogue)
        app.catalogue.widget.set_current_page(1)
        self.click(self.find_button(app.catalogue.pages['providers'], 'Припинити пропозицію «Canonical service»'))
        dialog = next(w for w in getattr(Gtk.Window, 'list_toplevels')() if w.get_title() == 'Припинити пропозицію')
        self.addCleanup(dialog.destroy)
        caption = next(w for w in descendants(dialog) if isinstance(w, Gtk.Label)
                       and w.get_text() == 'Перший місяць без послуги (РРРР-ММ)')
        self.fill(caption.get_mnemonic_widget(), '2026-03')
        self.click(self.find_button(dialog, 'Перевірити'))
        self.assertIn('Оселя без збережених періодів · Canonical service · з 2026-03', self.rendered(dialog))
        self.click(self.find_button(dialog, 'Підтвердити припинення'))
        self.click(app.btn_dash)
        dashboard = app.dashboard.widget
        self.assertIn('Немає даних за цей період', self.rendered(dashboard))
        self.assertIn('«Canonical service» · Canonical provider · припинення з 2026-03', self.rendered(dashboard))
        self.assertNotIn('Інша пропозиція', self.rendered(dashboard))

        previous = self.find_button(dashboard, 'Змінити постачальника')
        controls = previous.get_parent()
        narrow, wide, _, _ = controls.measure(Gtk.Orientation.HORIZONTAL, -1)
        self.assertGreater(wide, narrow)
        self.assertGreater(controls.measure(Gtk.Orientation.VERTICAL, narrow)[1],
                           controls.measure(Gtk.Orientation.VERTICAL, wide)[1])
        self.choose(self.shell_selector(app), self.b)
        self.assertNotIn('припинення з 2026-03', self.rendered(dashboard))
        with patch.object(app, 'show_error_dialog') as error:
            previous.emit('clicked')
            error.assert_called_once()
        self.choose(self.shell_selector(app), home)

        self.click(app.btn_services)
        setup_editor = self.open(app.services, 'catalogue')
        self.fill(setup_editor.entries['month'], '2026-02')
        self.choose(setup_editor.choices['service'], 'other')
        self.choose(setup_editor.choices['service'], 'canonical')
        provider_choice = setup_editor.choices['provider']
        account_choice = setup_editor.choices['account']
        self.assertEqual(provider.supplier_id, provider_choice.get_selected_key())
        original = provider.supplier_id
        first_draft = next(key for key in (accounts[original].account_id, draft_accounts[original])
                           if key != account_choice.get_selected_key())
        self.choose(account_choice, first_draft)
        self.fill(setup_editor.entries['month'], '2026-03')
        self.assertFalse(provider_choice.set_selected_key(provider.supplier_id))
        self.assertEqual(alternate.supplier_id, provider_choice.get_selected_key())
        self.fill(setup_editor.entries['month'], '2026-02')
        self.assertEqual(provider.supplier_id, provider_choice.get_selected_key())
        self.assertEqual(first_draft, account_choice.get_selected_key())
        self.fill(setup_editor.entries['month'], '2026-03')
        fallback = alternate.supplier_id
        fallback_draft = next(key for key in (accounts[fallback].account_id, draft_accounts[fallback])
                              if key != account_choice.get_selected_key())
        self.choose(account_choice, fallback_draft)
        self.fill(setup_editor.entries['month'], '2026-02')
        self.assertEqual(alternate.supplier_id, provider_choice.get_selected_key())
        self.assertEqual(fallback_draft, account_choice.get_selected_key())
        self.choose(setup_editor.choices['service'], 'other')
        self.assertTrue(setup_editor.choices['provider'].set_selected_key(provider.supplier_id))
        setup_editor.window.destroy()

        self.click(app.btn_dash)
        retained_switch = self.find_button(dashboard, 'Змінити постачальника')
        month = workflow.period_form('2026-04')
        workflow.submit_period(month.submission({}))
        self.assertEqual([unaffected.service_id], [row.service_id for row in self.periods.read(home, '2026-04').charges])
        with patch.object(app, 'show_error_dialog') as error:
            retained_switch.emit('clicked')
            self.assertIn('Послуга або її доступність змінилася', error.call_args.args[1])
        app.refresh_dashboard()
        retained = self.find_button(dashboard, 'Припинити послугу')
        self.store.set_activity(home, affected.service_id, '2026-06', False, expected_revision=affected.revision)
        with patch.object(app, 'show_error_dialog') as error:
            retained.emit('clicked')
            self.assertIn('Послуга або її доступність змінилася', error.call_args.args[1])
        app.refresh_dashboard()
        self.assertIn('Змінити постачальника з 2026-05', self.rendered(dashboard))
        self.click(self.find_button(dashboard, 'Припинити послугу'))
        cease = app.services.dialogs[-1]
        self.assertEqual('2026-03', cease.text('month'))
        before = self.native_facts()
        preview = self.find_button(cease.box, 'Перевірити')
        self.click(preview)
        self.assertIn('поточний', cease.error.get_text())
        self.assertFalse(cease.save.get_sensitive())
        self.assertEqual(before, self.native_facts())
        self.now = datetime(2026, 4, 21)
        self.click(preview)
        self.assertIn('«Canonical service» неактивна з 2026-03', self.rendered(cease.box))
        self.click(self.find_button(cease.box, 'Закрити'))

        self.click(self.find_button(dashboard, 'Змінити постачальника'))
        switch = app.services.dialogs[-1]
        self.assertEqual('2026-05', switch.text('month'))
        self.assertIn('Чинний постачальник: Canonical provider', self.rendered(switch.box))
        self.choose(switch.choices['provider'], alternate.supplier_id)
        self.choose(switch.choices['method'], 'fixed')
        self.choose(switch.choices['plan'], 'alternate')
        account = accounts[alternate.supplier_id].account_id
        self.choose(switch.choices['account'], account)
        self.click(switch.save)
        self.assertIn('поточний', switch.error.get_text())
        self.assertEqual('2026-05', switch.text('month'))
        self.assertEqual(before, self.native_facts())
        self.now = datetime(2026, 5, 21)
        self.click(switch.save)
        self.assertFalse(switch.window.get_visible())
        self.assertIn('припинення з 2026-03', self.rendered(dashboard))
        self.assertIn('Немає доступного місяця для зміни постачальника.', self.rendered(dashboard))
        self.assertEqual(provider.supplier_id, workflow.resolve_service(affected.service_id, '2026-02').assignment.provider_id)
        assignment = workflow.resolve_service(affected.service_id, '2026-05').assignment
        self.assertEqual((alternate.supplier_id, account, 'alternate'),
                         (assignment.provider_id, assignment.account_id, assignment.plan_id))

        cutoff = ProviderCutoff(alternate.supplier_id, 'canonical', '2026-05')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        app.refresh_dashboard()
        self.click(self.find_button(dashboard, 'Змінити постачальника'))
        empty_switch = app.services.dialogs[-1]
        self.assertEqual('2026-05', empty_switch.text('month'))
        self.assertFalse(empty_switch.choices['provider'].get_visible())
        self.assertTrue(any(isinstance(widget, Gtk.Label) and widget.get_visible()
                            and widget.get_text() == 'Немає доступних варіантів: постачальник'
                            for widget in descendants(empty_switch.box)))

    def test_archive_opens_late_final_readings_for_exact_household_and_month(self):
        from ui.period_form import GtkPeriodForm

        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / 'archive.sqlite'
        now = [datetime(2026, 2, 21)]
        desktop = build_desktop_application(database=database, clock=lambda: now[0])
        workflow = desktop.workflows
        home = workflow.create_household(self.workspace(workflow), 'Оселя з кінцевим показником', None)
        other = workflow.create_household(self.workspace(workflow), 'Інша оселя', None)
        context = workflow.select_household(home.household_id)
        provider = workflow.create_provider('Постачальник').supplier_id
        personal = workflow.create_supplier_account(context, provider, '123')
        account = workflow.create_account(context, 'Оплата', personal.supplier_account_id)
        stream = workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),)).stream.stream_id

        def service(key, title):
            workflow.save_catalog_service_with_providers(CatalogServiceCommand(CatalogService(key, title)), (provider,), ())
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                key, provider, key, title,
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', 'water',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('water', 'Обсяг', 'м³'),),
            ))
            binding = MeasurementBinding('new', 'volume', 'water', '2026-01', (MeterCapability(stream, 'main', 'м³'),))
            return workflow.commit_service(workflow.prepare_service(ServiceSetup(
                home.household_id, provider, account.account_id, 'metered', '2026-01', key,
                plan_id=key, bindings=(binding,),
            )))

        affected = service('water', 'Вода')
        shared = service('shared', 'Спільний облік')
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        january = workflow.period_form('2026-01')
        workflow.submit_period(january.submission({field.key: '110' for group in january.groups for field in group.fields}))
        cutoff = ProviderCutoff(provider, 'water', '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))

        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=desktop, database=database)
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.refresh_meters()
        self.assertNotIn('final-readings', app.meters.controls)
        page = app.household_management
        app.services.refresh()
        self.pages.append(app.services)
        self.choose(self.shell_selector(app), GtkHouseholdShell.MANAGEMENT)
        self.pages.append(page)
        active_archive = self.open(page, (home.household_id, 'archive'))
        self.click(active_archive.save)
        self.assertIn('Спочатку припиніть активну або заплановану послугу', active_archive.error.get_text())
        self.assertIn('«Послуги»', active_archive.error.get_text())
        self.assertFalse(self.find_button(active_archive.box, 'Відкрити показники').get_visible())
        self.click(self.find_button(active_archive.box, 'Закрити'))
        self.choose(self.shell_selector(app), home.household_id)
        self.click(self.find_button(app.dashboard.widget, 'Припинити послугу'))
        cease = app.services.dialogs[-1]
        self.assertEqual('2026-02', cease.text('month'))
        self.click(self.find_button(cease.box, 'Перевірити'))
        self.click(cease.save)
        self.assertFalse(workflow.resolve_service(affected.service_id, '2026-02').activity.active)
        self.assertIsNone(workflow.list_streams()[0].episodes[0].closing)
        now[0] = datetime(2026, 3, 21)
        workflow.submit_activity(workflow.activity_form(shared.service_id, '2026-03', active=False))
        now[0] = datetime(2026, 4, 21)
        self.assertEqual('2026-03', workflow.period_form().period)
        self.choose(self.shell_selector(app), other.household_id)

        def persisted():
            with closing(connect(database)) as reopened:
                return tuple(tuple(reopened.execute(query)) for query in (
                    'SELECT household_id FROM household_archive_status ORDER BY household_id',
                    'SELECT household_id,month,service_id FROM household_charges ORDER BY month,service_id',
                    'SELECT * FROM metering_episode_values ORDER BY rowid',
                ))

        def rejected_archive():
            self.choose(self.shell_selector(app), GtkHouseholdShell.MANAGEMENT)
            editor = self.open(page, (home.household_id, 'archive'))
            self.click(editor.save)
            self.assertTrue(editor.window.get_visible())
            self.assertIn('Завершіть облік за 2026-02', editor.error.get_text())
            self.assertEqual(other.household_id, self.workspace(workflow).household_id)
            return editor

        before = persisted()
        stale = rejected_archive()
        self.choose(self.shell_selector(app), home.household_id)
        self.choose(self.shell_selector(app), other.household_id)
        self.click(self.find_button(stale.box, 'Відкрити показники за 2026-02'))
        self.assertIn('Робочий простір змінився', stale.error.get_text())
        self.assertEqual(before, persisted())
        stale.window.destroy()

        editor = rejected_archive()
        forms = []

        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form

        with patch('app_gtk.GtkPeriodForm', side_effect=capture):
            self.click(self.find_button(editor.box, 'Відкрити показники за 2026-02'))
        self.assertEqual(home.household_id, self.workspace(workflow).household_id)
        self.assertEqual(home.household_id, self.shell_selector(app).get_selected_key())
        period, = forms
        self.assertEqual('2026-02', period._period_entry.get_text())
        self.assertEqual(before, persisted())
        self.assertEqual([f'stream.{stream}.2026-02.main'], list(period._entries))
        self.fill(next(iter(period._entries.values())), '120')
        self.click(period._save)
        archive, charges, _ = persisted()
        self.assertEqual((), archive)
        self.assertEqual([shared.service_id], [key for _, month, key in charges if month == '2026-02'])
        self.assertEqual(self.values('120'), workflow.list_streams()[0].episodes[0].closing_values)
        self.choose(self.shell_selector(app), GtkHouseholdShell.MANAGEMENT)
        self.click(self.open(page, (home.household_id, 'archive')).save)
        archive, final_charges, _ = persisted()
        self.assertEqual(((home.household_id,),), archive)
        self.assertEqual(charges, final_charges)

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
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', 'water',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('water', 'Обсяг', 'м³'),),
            ))
        stream = workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),)).stream.stream_id
        source = MeterCapability(stream, 'main', 'м³')
        service = workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home.household_id, first, accounts['old'], 'metered', '2026-01', 'water', plan_id='old',
            bindings=(MeasurementBinding('new', 'volume', 'water', '2026-01', (source,)),),
        )))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        cutoff = ProviderCutoff(first, 'water', cutoff_month)
        if not late:
            workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        storage = SQLiteHouseholds(connection_factory(database), desktop_clock=lambda: now[0])
        storage.commit_service(storage.prepare_service(ServiceChange(
            home.household_id, service.service_id, second, accounts['new'], 'metered', replacement_month, 'new',
            bindings=(MeasurementBinding(service.service_id, 'volume', 'water', replacement_month, (source,)),),
        )))
        return database, now, desktop, home, other, service, stream, first, second

    def save_native_absent_bill(self, workflow, month, service_id):
        from ui.billing_forms import GtkBilledForm
        from ui.period_form import GtkPeriodForm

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
        original, = workflow.list_streams()
        SQLiteMetering(connection_factory(database)).save_monthly_reading(
            stream, original.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
            expected_revision=original.revision,
        )
        cutoff = ProviderCutoff(first, 'water', '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        closed, = workflow.list_streams()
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
        self.assertEqual((closed,), workflow.list_streams())
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('300'))
        reopened_stream, = workflow.list_streams()
        old, fresh = reopened_stream.episodes
        self.assertEqual(closed.episodes[0], old)
        self.assertEqual(('2026-04', self.values('300')), (fresh.opening.month, fresh.opening_values))

    def test_native_absent_bill_preserves_earlier_closed_final_reading(self):
        from ui.period_form import GtkPeriodForm

        database, now, desktop, home, _, service, stream, _, second = self.provider_gap_fixture(
            cutoff_month='2026-03', replacement_month='2026-04',
        )
        workflow = desktop.workflows
        now[0] = datetime(2026, 3, 21)
        workflow.submit_meter(workflow.meter_form(stream, 'remove'), self.values('120'))
        now[0] = datetime(2026, 5, 21)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=desktop, database=database)
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()

        def shortcuts():
            return [widget for widget in descendants(app.meters.widget)
                    if isinstance(widget, Gtk.Button) and widget.get_visible()
                    and widget.get_label() == 'Відкрити показники за 2026-02']

        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        self.save_native_absent_bill(workflow, '2026-04', service.service_id)
        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        forms = []

        def capture(*args):
            period = GtkPeriodForm(*args)
            forms.append(period)
            return period

        with patch('app_gtk.GtkPeriodForm', side_effect=capture):
            self.click(shortcuts()[0])
        period, = forms
        self.assertEqual('2026-02', period._period_entry.get_text())
        self.assertEqual([f'stream.{stream}.2026-01.main'], list(period._entries))
        self.fill(next(iter(period._entries.values())), '110')
        self.click(period._save)
        with closing(connect(database)) as reopened:
            final, absent = reopened.execute(
                'SELECT month,calculated,billed FROM household_charges WHERE household_id=? AND service_id=? ORDER BY month',
                (home.household_id, service.service_id),
            ).fetchall()
            self.assertEqual(('2026-02', Decimal('20'), None), (final[0], Decimal(final[1]), final[2]))
            self.assertEqual(('2026-04', None, '42'), absent)
            self.assertEqual((second,), reopened.execute(
                'SELECT provider_id FROM household_charges WHERE household_id=? AND month=?',
                (home.household_id, '2026-04'),
            ).fetchone())
        self.assertEqual(self.values('120'), workflow.list_streams()[0].episodes[0].closing_values)
        self.assertEqual([], shortcuts())

    def confirm_late_water_cutoff(self, app):
        self.click(app.btn_catalogue)
        app.catalogue.widget.set_current_page(1)
        provider_tab = app.catalogue.pages['providers']
        actions = [widget for widget in descendants(provider_tab)
                   if isinstance(widget, Gtk.Button) and widget.get_label() == 'Припинити пропозицію «Вода»']
        self.assertEqual(2, len(actions))
        self.click(actions[0])
        dialog = next(w for w in getattr(Gtk.Window, 'list_toplevels')() if w.get_title() == 'Припинити пропозицію')
        self.addCleanup(dialog.destroy)
        caption = next(w for w in descendants(dialog) if isinstance(w, Gtk.Label)
                       and w.get_text() == 'Перший місяць без послуги (РРРР-ММ)')
        self.fill(caption.get_mnemonic_widget(), '2026-02')
        self.click(self.find_button(dialog, 'Перевірити'))
        self.assertIn('Оселя · Вода · з 2026-02', self.rendered(dialog))
        self.click(self.find_button(dialog, 'Підтвердити припинення'))

    def test_native_late_cutoff_bills_closed_final_month_with_successor(self):
        from ui.period_form import GtkPeriodForm

        database, now, desktop, home, _, service, stream, first, _ = self.provider_gap_fixture(late=True)
        workflow = desktop.workflows
        original, = workflow.list_streams()
        meters = SQLiteMetering(connection_factory(database))
        meters.save_monthly_reading(
            stream, original.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
            expected_revision=original.revision,
        )
        now[0] = datetime(2026, 4, 21)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=desktop, database=database)
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.confirm_late_water_cutoff(app)
        self.assertEqual((ProviderCutoff(first, 'water', '2026-02'),), workflow.list_provider_cutoffs())
        app.refresh_meters()

        def shortcuts():
            return [widget for widget in descendants(app.meters.widget)
                    if isinstance(widget, Gtk.Button) and widget.get_visible()
                    and widget.get_label() == 'Відкрити показники за 2026-01']

        self.assertEqual(1, len(shortcuts()))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('300'))
        before, = workflow.list_streams()
        closed, successor = before.episodes
        self.assertEqual(self.values('110'), closed.closing_values)
        self.assertEqual('2026-03', successor.opening.month)
        app.refresh_meters()
        self.assertEqual(1, len(shortcuts()))
        forms = []

        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form

        with patch('app_gtk.GtkPeriodForm', side_effect=capture):
            self.click(shortcuts()[0])
        period, = forms
        self.assertEqual('2026-01', period._period_entry.get_text())
        self.assertEqual({}, period._entries)
        self.click(period._save)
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
        original, = workflow.list_streams()
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=desktop, database=database)
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.confirm_late_water_cutoff(app)
        self.assertEqual((ProviderCutoff(first, 'water', '2026-02'),), workflow.list_provider_cutoffs())
        self.assertEqual((original,), workflow.list_streams())
        app.refresh_meters()
        self.assertTrue(any(isinstance(widget, Gtk.Button) and widget.get_visible()
                            and widget.get_label() == 'Відкрити показники за 2026-01'
                            for widget in descendants(app.meters.widget)))
        with closing(connect(database)) as reopened:
            self.assertEqual([], reopened.execute(
                'SELECT * FROM household_charges WHERE household_id=? AND service_id=?', (home.household_id, service.service_id),
            ).fetchall())
            self.assertEqual([], reopened.execute(
                "SELECT closing_month FROM metering_episodes WHERE stream_id=? AND closing_month IS NOT NULL", (stream,),
            ).fetchall())

    def test_meters_opens_pending_final_month_before_separate_gap_installation(self):
        from ui.period_form import GtkPeriodForm

        database, now, desktop, home, other, service, stream, _, second = self.provider_gap_fixture()
        workflow = desktop.workflows
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=desktop, database=database)
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.refresh_meters()
        caption = 'Відкрити показники за 2026-01'

        def shortcuts():
            return [widget for widget in descendants(app.meters.widget)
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
        self.assertFalse(app.meters.controls['install'].get_sensitive())
        self.assertEqual(1, len(shortcuts()), 'Active replacement must preserve the exact January Meters action')
        self.assertEqual(1, february_shortcuts)
        context = self.workspace(workflow)
        independent = workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),)).stream.stream_id
        account = workflow.resolve_service(service.service_id, '2026-03').assignment.account_id
        workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home.household_id, second, account, 'metered', '2026-03', 'water',
            title='Окремий облік', plan_id='new',
            bindings=(MeasurementBinding('new', 'volume', 'water', '2026-03',
                                         (MeterCapability(independent, 'main', 'м³'),)),),
        )))
        workflow.submit_meter(workflow.meter_form(independent, 'install'), self.values('200'))
        before = persisted()
        now[0] = datetime(2026, 4, 21)
        app.refresh_dashboard()
        dashboard = self.rendered(app.dashboard.widget)
        self.assertIn('Окремий облік: потрібні показники за 2026-03', dashboard)
        with self.subTest(surface='dashboard'):
            self.assertNotIn('Вода: потрібні показники', dashboard)
        with self.subTest(surface='ordinary form'), patch.object(app, 'show_error_dialog') as error:
            with patch('app_gtk.GtkPeriodForm', wraps=GtkPeriodForm) as ordinary_form:
                self.click(app.btn_readings)
            self.assertEqual(0, ordinary_form.call_count)
            self.assertIn('2026-01', error.call_args.args[1])
            self.assertIn('«Лічильники»', error.call_args.args[1])
        self.assertEqual(before, persisted())
        app.refresh_meters()
        page = app.meters
        self.click(page.controls['remove'])
        self.assertIn('2026-01', page.error.get_text())
        self.assertIn('показники', page.error.get_text())
        self.assertEqual(before, persisted())
        stale, = shortcuts()
        forms = []

        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form

        with patch('app_gtk.GtkPeriodForm', side_effect=capture):
            self.choose(self.shell_selector(app), other.household_id)
            self.choose(self.shell_selector(app), home.household_id)
            self.click(stale)
            self.assertEqual([], forms)
            self.assertEqual(before, persisted())
            current, = shortcuts()
            now[0] = datetime(2026, 1, 21)
            self.click(current)
            self.assertEqual([], forms)
            self.assertEqual(before, persisted())
            now[0] = datetime(2026, 4, 21)
            self.click(current)
        period, = forms
        self.assertEqual('2026-01', period._period_entry.get_text())
        self.assertEqual(before, persisted())
        self.assertEqual([f'stream.{stream}.2026-01.main'], list(period._entries))
        self.fill(next(iter(period._entries.values())), '110')
        self.click(period._save)
        archive, charges, _, _ = persisted()
        self.assertEqual((), archive)
        self.assertEqual((('2026-01', service.service_id),), charges)
        reopened = build_desktop_workflow(database=database, clock=lambda: now[0])
        reopened.select_household(home.household_id)
        episode, = next(item.episodes for item in reopened.list_streams() if item.stream.stream_id == stream)
        self.assertEqual('2026-01', episode.closing.month if episode.closing else None)
        self.assertEqual(self.values('110'), episode.closing_values)
        self.assertEqual([], shortcuts())
        page = app.meters
        self.pages.append(page)
        install = self.open(page, 'install')
        self.assertIn('Місяць операції: 2026-03', self.rendered(install.box))
        self.fill(install.entries['main'], '300')
        self.click(install.save)
        _, replacement = next(item.episodes for item in reopened.list_streams() if item.stream.stream_id == stream)
        self.assertEqual('2026-03', replacement.opening.month)
        self.assertEqual(self.values('300'), replacement.opening_values)

    def test_native_catalogue_setup_keeps_default_provider_during_month_edits(self):
        workflow = self.workflow
        context = self.workspace(workflow)
        original = workflow.create_provider('A · Початковий').supplier_id
        fallback = workflow.create_provider('B · Інший').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('dated-draft', 'Послуга з датою')), (original, fallback), (),
        )
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('draft-other', 'Інша послуга')), (fallback,), (),
        )
        accounts = {}
        submission_owner = workflow.create_provider('C · Подання').supplier_id
        submission_id = workflow.create_supplier_account(context, submission_owner, '123').supplier_account_id
        for provider in (original, fallback):
            personal = workflow.create_supplier_account(context, provider, '123')
            accounts[provider] = workflow.create_account(context, 'Рахунок', personal.supplier_account_id).account_id
        workflow.select_household(self.b)
        foreign_id = workflow.create_supplier_account(
            self.workspace(workflow), submission_owner, '456',
        ).supplier_account_id
        workflow.select_household(self.a)
        cutoff = ProviderCutoff(original, 'dated-draft', '2026-03')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        page = self.make_page('services')

        def open_setup():
            editor = self.open(page, 'catalogue')
            self.fill(editor.entries['month'], '2026-02')
            self.choose(editor.choices['service'], 'draft-other')
            self.choose(editor.choices['service'], 'dated-draft')
            self.assertEqual(original, editor.choices['provider'].get_selected_key())
            return editor

        before = self.native_facts()
        editor = open_setup()
        submission = editor.choices['submission']
        self.assertEqual('', submission.get_selected_key())
        model = submission.get_model()
        captions = {model.get_string(i) for i in range(model.get_n_items())}
        self.assertEqual({'A · Початковий · 123', 'B · Інший · 123', 'C · Подання · 123'},
                         {caption for caption in captions if caption.endswith(' · 123')})
        self.assertFalse(submission.set_selected_key(foreign_id))
        self.choose(editor.choices['method'], 'monthly_amount')
        self.fill(editor.entries['month'], '2026-03')
        self.assertEqual(fallback, editor.choices['provider'].get_selected_key())
        self.choose(submission, submission_id)
        self.click(editor.save)
        self.assertIn('поточний', editor.error.get_text())
        self.assertEqual(before, self.native_facts())
        self.fill(editor.entries['month'], '2026-02')
        self.assertEqual(original, editor.choices['provider'].get_selected_key())
        self.assertEqual(accounts[original], editor.choices['account'].get_selected_key())
        self.choose(editor.choices['provider'], fallback)
        self.choose(editor.choices['method'], 'fixed')
        self.choose(editor.choices['provider'], original)
        self.choose(editor.choices['method'], 'monthly_amount')
        self.assertEqual(submission_id, submission.get_selected_key())
        previous = {service.service_id for service in workflow.list_services()}
        self.click(editor.save)
        self.assertFalse(editor.window.get_visible())
        created, = [service.service_id for service in workflow.list_services() if service.service_id not in previous]
        assignment = workflow.resolve_service(created, '2026-02').assignment
        self.assertEqual((original, accounts[original]), (assignment.provider_id, assignment.account_id))
        self.assertEqual(submission_id, assignment.submission_supplier_account_id)

        untouched = open_setup()
        self.fill(untouched.entries['month'], '2026-03')
        self.assertEqual(fallback, untouched.choices['provider'].get_selected_key())
        self.fill(untouched.entries['month'], '2026-02')
        self.assertEqual(original, untouched.choices['provider'].get_selected_key())
        self.fill(untouched.entries['month'], '2026-03')
        self.choose(untouched.choices['method'], 'monthly_amount')
        self.fill(untouched.entries['month'], '2026-02')
        self.assertEqual(fallback, untouched.choices['provider'].get_selected_key())
        self.assertEqual(accounts[fallback], untouched.choices['account'].get_selected_key())

        self.choose(untouched.choices['submission'], submission_id)
        self.fill(untouched.entries['month'], '2026-13')
        self.choose(untouched.choices['service'], 'draft-other')
        self.choose(untouched.choices['service'], 'dated-draft')
        self.choose(untouched.choices['method'], 'fixed')
        self.fill(untouched.entries['month'], '2026-02')
        self.assertEqual(original, untouched.choices['provider'].get_selected_key())
        self.assertEqual('', untouched.choices['submission'].get_selected_key())

    def test_native_canonical_provider_switch_retains_explicit_sum_and_authority(self):
        workflow = self.workflow
        context = self.workspace(workflow)
        first = workflow.create_provider('Старий постачальник').supplier_id
        second = workflow.create_provider('Новий постачальник').supplier_id
        foreign = workflow.create_provider('Сторонній постачальник').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('switch-water', 'Вода для переходу')), (first, second), (),
        )
        accounts = {}
        personal_accounts = {}
        for provider, name, component, role in (
            (first, 'old', 'volume', 'water'), (second, 'new', 'usage', 'volume'),
        ):
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                name, provider, 'switch-water', name,
                (TariffComponentDefinition(component, 'Обсяг', ChargeKind.METERED, 'м³', role,
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole(role, 'Обсяг', 'м³'),),
            ))
            supplier = workflow.create_supplier_account(context, provider, name)
            personal_accounts[provider] = supplier.supplier_account_id
            accounts[provider] = workflow.create_account(context, name, supplier.supplier_account_id).account_id
        ids = [workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),)).stream.stream_id
               for _ in range(2)]
        members = tuple(MeterCapability(identity, 'main', 'м³') for identity in ids)
        setup = ServiceSetup(self.a, first, accounts[first], 'metered', '2026-02', 'switch-water', 'Питна вода',
                             'old', submission_supplier_account_id=personal_accounts[first],
                             bindings=(MeasurementBinding('new', 'volume', 'water', '2026-02', members, 'SUM'),))
        service = workflow.commit_service(workflow.prepare_service(setup))
        later = ServiceChange(self.a, service.service_id, second, accounts[second], 'metered', '2026-06', 'new',
                              submission_supplier_account_id=personal_accounts[second],
                              bindings=(MeasurementBinding(service.service_id, 'usage', 'volume', '2026-06', members, 'SUM'),))
        self.store.commit_service(self.store.prepare_service(later))
        app = self.open_services_from_shell()
        row = (service.service_id, 'switch')
        self.assertEqual('Змінити постачальника', app.services.controls[row].get_label())
        before = self.native_facts()
        cancelled = self.open(app.services, row)
        self.fill(cancelled.entries['month'], '2026-03')
        submission = cancelled.choices['submission']
        self.assertEqual(personal_accounts[first], submission.get_selected_key())
        self.fill(cancelled.entries['month'], '2026-06')
        self.assertEqual(personal_accounts[second], submission.get_selected_key())
        self.choose(submission, '')
        self.fill(cancelled.entries['month'], '2026-03')
        self.assertEqual('', submission.get_selected_key())
        self.assertEqual('', cancelled.choices['provider'].get_selected_key())
        self.click(self.find_button(cancelled.box, 'Закрити'))
        self.assertEqual(before, self.native_facts())

        def prepare():
            editor = self.open(app.services, row)
            self.assertNotIn('service', editor.choices)
            self.assertIn('Вода для переходу', self.rendered(editor.box))
            self.assertIn('Питна вода', self.rendered(editor.box))
            self.fill(editor.entries['month'], '2026-06')
            self.choose(editor.choices['submission'], personal_accounts[first])
            self.assertEqual('', editor.choices['provider'].get_selected_key())
            self.assertFalse(editor.choices['provider'].set_selected_key(second))
            self.choose(editor.choices['provider'], first)
            self.fill(editor.entries['month'], '2026-03')
            self.assertFalse(editor.choices['provider'].set_selected_key(first))
            self.assertFalse(editor.choices['provider'].set_selected_key(foreign))
            self.choose(editor.choices['provider'], second)
            self.assertFalse(editor.choices['account'].set_selected_key(accounts[first]))
            self.choose(editor.choices['account'], accounts[second])
            self.choose(editor.choices['plan'], 'new')
            return editor

        stale = prepare()
        source = ('source', 'usage')
        self.assertEqual('', stale.choices[source].get_selected_key())
        self.click(stale.save)
        self.assertIn('Оберіть джерело', stale.error.get_text())
        self.assertTrue(stale.error.get_visible())
        self.assertEqual(before, self.native_facts())
        chosen = ('SUM', tuple(sorted(members, key=lambda item: item.stream_id)))
        self.choose(stale.choices[source], chosen)
        self.choose(self.shell_selector(app), self.b)
        self.choose(self.shell_selector(app), self.a)
        self.click(stale.save)
        self.assertIn('Робочий простір змінився', stale.error.get_text())
        self.assertEqual('2026-03', stale.entries['month'].get_text())
        self.assertEqual(chosen, stale.choices[source].get_selected_key())
        self.assertEqual(before, self.native_facts())
        stale.window.destroy()

        valid = prepare()
        self.choose(valid.choices[source], chosen)
        self.fill(valid.entries['month'], '2026-13')
        self.assertEqual(personal_accounts[first], valid.choices['submission'].get_selected_key())
        self.fill(valid.entries['month'], '2026-06')
        self.assertFalse(valid.choices['provider'].set_selected_key(second))
        self.fill(valid.entries['month'], '2026-03')
        self.assertEqual(second, valid.choices['provider'].get_selected_key())
        self.assertEqual(accounts[second], valid.choices['account'].get_selected_key())
        self.assertEqual('new', valid.choices['plan'].get_selected_key())
        self.assertEqual(chosen, valid.choices[source].get_selected_key())
        self.click(valid.save)
        self.assertIn('поточний', valid.error.get_text())
        self.assertEqual(before, self.native_facts())
        self.now = datetime(2026, 3, 21)
        self.click(valid.save)
        self.assertFalse(valid.window.get_visible())
        earlier = workflow.resolve_service(service.service_id, '2026-02')
        after = workflow.resolve_service(service.service_id, '2026-03')
        future = workflow.resolve_service(service.service_id, '2026-06')
        self.assertEqual(first, earlier.assignment.provider_id)
        self.assertEqual((second, accounts[second], 'new'), (
            after.assignment.provider_id, after.assignment.account_id, after.assignment.plan_id,
        ))
        self.assertEqual(personal_accounts[first], after.assignment.submission_supplier_account_id)
        self.assertEqual(personal_accounts[second], future.assignment.submission_supplier_account_id)
        self.assertEqual('2026-06', future.assignment.effective_month)
        assert after.measurement_bindings is not None
        binding, = after.measurement_bindings
        self.assertEqual(('usage', 'volume', 'SUM', set(members)),
                         (binding.component_key, binding.role_key, binding.operation, set(binding.sources)))

    def test_native_preset_confirmation_retires_after_month_edit(self):
        service = self.services[self.a].service_id
        account = self.accounts[self.a]
        supplier = self.plan.supplier_id
        assert supplier is not None
        personal = self.workflow.create_supplier_account(self.workflow.context, supplier, 'Replacement')
        changed_account = self.workflow.create_account(self.workflow.context, 'Replacement', personal.supplier_account_id)
        self.assertNotEqual(account.account_id, changed_account.account_id)
        self.now = datetime(2026, 4, 21)
        assignment = self.workflow.assignment_form(service, '2026-03')
        self.workflow.submit_assignment(replace(assignment, submission_supplier_account_id=account.supplier_account_id))
        page = self.make_page('services')
        for route in ('assignment', 'disable', 'resume'):
            with self.subTest(invalid_calendar=route):
                malformed = self.open(page, (service, route))
                self.fill(malformed.entries['month'], '2026-13')
                self.click(malformed.save)
                self.assertIn('РРРР-ММ', malformed.error.get_text())
                malformed.window.destroy()
        for route, month, next_month, prepare_caption, confirm_caption in (
            ('assignment', '2026-02', '2026-03', 'Завантажити місяць', 'Зберегти призначення'),
            ('disable', '2026-02', '2026-03', 'Перевірити', 'Підтвердити вимкнення'),
            ('resume', '2026-06', '2026-05', 'Підготувати початкові показники', 'Відновити'),
        ):
            with self.subTest(route=route):
                if route == 'resume':
                    self.now = datetime(2026, 6, 21)
                    self.save(self.a, '2026-04')
                    blocked = self.open(page, (service, route))
                    self.fill(blocked.entries['month'], '2026-04')
                    self.click(blocked.save)
                    saved_facts = self.native_facts()
                    self.click(blocked.save)
                    self.assertIn('збережений', blocked.error.get_text())
                    self.assertEqual(saved_facts, self.native_facts())
                    blocked.window.destroy()
                future = '2026-07' if route == 'resume' else '2026-05'
                editor = self.open(page, (service, route))
                prepare = self.find_button(editor.box, prepare_caption)
                self.fill(editor.entries['month'], month)
                self.click(prepare)
                old = self.find_button(editor.box, confirm_caption)
                before = self.native_facts()
                if route == 'assignment':
                    self.choose(editor.choices['account'], changed_account.account_id)
                elif route == 'resume':
                    self.fill(editor.entries[('a', 'main')], '120')
                self.fill(editor.entries['month'], next_month)
                self.assertFalse(old.get_sensitive())
                old.emit('clicked')
                self.drain()
                self.assertEqual(before, self.native_facts())
                self.assertTrue(editor.window.get_visible())
                self.fill(editor.entries['month'], future)
                self.click(prepare)
                self.assertIn('поточний', editor.error.get_text())
                self.assertEqual(future, editor.text('month'))
                if route == 'assignment':
                    self.assertEqual(changed_account.account_id, editor.key('account'))
                elif route == 'resume':
                    self.assertEqual('120', editor.text(('a', 'main')))
                self.fill(editor.entries['month'], month)
                old.emit('clicked')
                self.drain()
                self.assertEqual(before, self.native_facts())
                self.assertTrue(editor.window.get_visible())
                if route == 'assignment':
                    self.fill(editor.entries['month'], next_month)
                    self.click(prepare)
                    self.assertEqual(changed_account.account_id, editor.key('account'))
                    self.assertEqual(account.supplier_account_id, editor.key('submission'))
                    self.click(editor.save)
                    self.assertEqual(self.accounts[self.a].account_id,
                                     self.workflow.resolve_service(service, month).assignment.account_id)
                    self.assertEqual(changed_account.account_id,
                                     self.workflow.resolve_service(service, next_month).assignment.account_id)
                elif route == 'disable':
                    self.fill(editor.entries['month'], next_month)
                    self.click(prepare)
                    self.assertIn('Неактивна з 2026-04', self.rendered(editor.box))
                    self.click(editor.save)
                    self.assertTrue(self.workflow.resolve_service(service, '2026-03').activity.active)
                    self.assertFalse(self.workflow.resolve_service(service, '2026-04').activity.active)
                    self.save(self.a, '2026-02', '115')
                    self.save(self.a, '2026-03', '117')
                else:
                    self.fill(editor.entries['month'], next_month)
                    self.click(prepare)
                    self.assertEqual('120', editor.text(('a', 'main')))
                    self.click(editor.save)
                    self.assertFalse(self.workflow.resolve_service(service, '2026-04').activity.active)
                    self.assertTrue(self.workflow.resolve_service(service, next_month).activity.active)
                    _, history = self.workflow.service_histories(service)
                    self.assertNotIn(month, {row.effective_month for row in history})
                self.assertFalse(editor.window.get_visible())

    def test_native_preset_setup_rejects_future_and_saved_period_without_more_streams(self):
        page = self.make_page('services')
        editor = self.open(page, 'new')
        self.choose(editor.choices['preset'], 'water')
        self.choose(editor.choices['account'], self.accounts[self.a].account_id)
        self.choose(editor.choices['plan'], self.plan.plan_id)
        self.fill(editor.entries['title'], 'Ще одна послуга')
        self.fill(editor.entries['month'], '2026-03')
        streams = self.workflow.list_streams()
        self.click(self.find_button(editor.box, 'Створити новий порожній потік для цього типу'))
        added, = set(self.workflow.list_streams()) - set(streams)
        self.assertEqual((), added.episodes)
        for key in (('source', 'supply'), ('source', 'drainage')):
            self.choose(editor.choices[key], '0')
        before = self.native_facts()
        for month, message in (('2026-03', 'поточний'), ('2026-01', 'збережений'), ('2026-13', 'РРРР-ММ')):
            with self.subTest(month=month):
                self.fill(editor.entries['month'], month)
                self.click(editor.save)
                self.assertIn(message, editor.error.get_text())
                self.assertEqual(month, editor.text('month'))
                self.assertEqual(before, self.native_facts())
        self.fill(editor.entries['month'], '2026-02')
        self.click(editor.save)
        self.assertFalse(editor.window.get_visible())
        added_service, = [s for s in self.workflow.list_services() if s.title == 'Ще одна послуга']
        _, history = self.workflow.service_histories(added_service.service_id)
        self.assertEqual(('2026-02',), tuple(row.effective_month for row in history))

    def test_native_resumption_restores_opening_after_contiguous_draft(self):
        service_id = self.services[self.a].service_id
        self.now = datetime(2026, 3, 21)
        page = self.make_page('services')
        disable = self.open(page, (service_id, 'disable'))
        self.submit(disable, month='2026-02')
        self.submit(disable)
        period = self.workflow.period_form('2026-02')
        self.workflow.submit_period(period.submission({
            field.key: '120' for group in period.groups for field in group.fields if field.editable
        }))

        self.now = datetime(2026, 4, 21)
        before = self.native_facts()
        resume = self.open(page, (service_id, 'resume'))
        opening = ('a', 'main')
        self.submit(resume, month='2026-04')
        self.fill(resume.entries[opening], '5')
        for month in ('2026-03', '2026-04'):
            self.fill(resume.entries['month'], month)
            self.click(self.find_button(resume.box, 'Підготувати початкові показники'))
            self.assertFalse(resume.error.get_visible())
            self.assertEqual({'month', opening} if month == '2026-04' else {'month'}, set(resume.entries))
        self.assertEqual(before, self.native_facts())
        self.assertEqual('5', resume.entries[opening].get_text())

        self.submit(resume)
        snapshot = next(s for s in self.workflow.list_streams() if s.stream.stream_id == 'a')
        self.assertEqual('2026-04', snapshot.episodes[-1].opening.month)
        self.assertEqual(self.values('5'), snapshot.episodes[-1].opening_values)

    def test_native_preset_resumption_explains_migration_cutover(self):
        self.conn.execute(
            "INSERT INTO household_migration_runs VALUES ('calendar-test','source','mapping','2026-02',1,'{}',0)",
        )
        self.conn.execute(
            "INSERT INTO household_migration_households VALUES ('calendar-test',?,'2026-02')", (self.a,),
        )
        self.conn.execute("UPDATE household_migration_runs SET completed=1 WHERE migration_id='calendar-test'")
        self.conn.commit()
        before = self.native_facts()
        page = self.make_page('services')
        editor = self.open(page, (self.services[self.a].service_id, 'resume'))
        self.fill(editor.entries['month'], '2026-01')
        self.click(editor.save)
        self.assertIn('перенесенню даних', editor.error.get_text())
        self.assertEqual(before, self.native_facts())

    def test_native_canonical_cessation_confirms_exact_cutoff_and_future_resumption(self):
        service = self.canonical_fixed_service()
        workflow = self.workflow
        ceased = self.store.set_activity(self.a, service.service_id, '2026-06', False,
                                         expected_revision=service.revision)
        resumed = self.store.set_activity(self.a, service.service_id, '2026-06', True,
                                          expected_revision=ceased.revision)
        self.now = datetime(2026, 4, 21)
        app = self.open_services_from_shell()
        row = (service.service_id, 'cease')
        self.assertEqual('Припинити послугу', app.services.controls[row].get_label())
        self.assertIn((self.services[self.a].service_id, 'disable'), app.services.controls)
        before = self.native_facts()
        cancelled = self.open(app.services, row)
        preview = self.find_button(cancelled.box, 'Перевірити')
        for bad_month, message in (('2026-13', 'РРРР-ММ'), ('2026-01', 'ще не налаштовано')):
            with self.subTest(month=bad_month):
                self.fill(cancelled.entries['month'], bad_month)
                self.click(preview)
                self.assertIn(message, cancelled.error.get_text())
                self.assertFalse(cancelled.save.get_sensitive())
        self.fill(cancelled.entries['month'], '2026-03')
        self.click(preview)
        self.assertIn('«Canonical service» неактивна з 2026-03', self.rendered(cancelled.box))
        self.assertIn('Заплановане відновлення з 2026-06', self.rendered(cancelled.box))
        self.click(self.find_button(cancelled.box, 'Закрити'))
        self.assertEqual(before, self.native_facts())

        stale = self.open(app.services, row)
        preview = self.find_button(stale.box, 'Перевірити')
        self.fill(stale.entries['month'], '2026-03')
        self.click(preview)
        self.assertTrue(stale.save.get_sensitive())
        self.fill(stale.entries['month'], '2026-04')
        self.assertFalse(stale.save.get_sensitive())
        self.assertNotIn('неактивна з 2026-03', self.rendered(stale.box))
        self.click(preview)
        self.assertIn('неактивна з 2026-04', self.rendered(stale.box))
        self.choose(self.shell_selector(app), self.b)
        self.click(stale.save)
        self.assertTrue(stale.error.get_visible())
        self.assertIn('Робочий простір змінився', stale.error.get_text())
        self.assertEqual('2026-04', stale.entries['month'].get_text())
        self.assertEqual(before, self.native_facts())
        stale.window.destroy()
        self.choose(self.shell_selector(app), self.a)

        revised = self.open(app.services, row)
        self.fill(revised.entries['month'], '2026-03')
        self.click(self.find_button(revised.box, 'Перевірити'))
        self.store.set_activity(self.a, service.service_id, '2026-08', False, expected_revision=resumed.revision)
        revised_facts = self.native_facts()
        self.click(revised.save)
        self.assertIn('Послуга змінилася', revised.error.get_text())
        self.assertEqual('2026-03', revised.entries['month'].get_text())
        self.assertEqual(revised_facts, self.native_facts())
        revised.window.destroy()
        app.services.refresh()

        valid = self.open(app.services, row)
        self.fill(valid.entries['month'], '2026-03')
        self.click(self.find_button(valid.box, 'Перевірити'))
        self.click(valid.save)
        self.assertFalse(valid.window.get_visible())
        for month, active in (('2026-02', True), ('2026-03', False), ('2026-05', False), ('2026-06', True)):
            self.assertEqual(active, workflow.resolve_service(service.service_id, month).activity.active)
            services = self.periods.editor(self.a, month).services
            self.assertEqual(active, any(item.service.service_id == service.service_id for item in services))

    @staticmethod
    def theme_selector(app):
        for widget in descendants(app.stack.get_visible_child()):
            if isinstance(widget, Gtk.Label) and widget.get_text() == 'Тема':
                selector = widget.get_mnemonic_widget()
                assert isinstance(selector, Gtk.DropDown)
                return selector
        raise AssertionError('Theme selector is missing')

    def test_missing_database_opens_catalogue_before_first_household(self):
        from tests.gtk_form_style_conformance import settle
        from tests.gtk_layout_polish_conformance import bounds, capture

        with TemporaryDirectory() as directory:
            database = Path(directory) / 'first.sqlite'
            def build(*, database, clock):
                return build_desktop_application(database=database, clock=lambda: datetime(2026, 2, 21))
            config = Path(directory) / 'config'
            self.enterContext(patch.dict('os.environ', {'XDG_CONFIG_HOME': str(config)}))
            manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
            self.addCleanup(manager.set_color_scheme, manager.get_color_scheme())
            parent_manager = cast(Adw.StyleManager, getattr(Adw.StyleManager, 'get_default')())
            self.addCleanup(parent_manager.set_color_scheme, parent_manager.get_color_scheme())
            parent_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            with (patch.object(UtilityTrackerApp, 'install_system_icon'),
                  patch.object(UtilityTrackerApp, '_build_desktop', side_effect=build)):
                app = UtilityTrackerApp(database=database, standalone=True)
                app.register(None)
                app.activate()
            self.addCleanup(app.win.destroy)
            self.assertTrue(database.is_file())
            workflows = app.workflows
            assert workflows is not None
            self.assertEqual((), workflows.list_households())
            self.assertEqual((), workflows.list_catalog_services())
            self.assertEqual((), workflows.list_suppliers())
            self.assertEqual((), workflows.list_service_tariff_plans())
            self.assertTrue(app.btn_settings.get_sensitive())
            self.click(app.btn_settings)
            self.assertEqual('settings', app.stack.get_visible_child_name())
            self.assertFalse(app.btn_readings.get_sensitive())
            selector = self.theme_selector(app)
            system_scheme = getattr(Adw.ColorScheme, 'DEFAULT')
            self.assertEqual(system_scheme, manager.get_color_scheme())
            self.assertEqual('Авто (як у системі)', selector.get_selected_item().get_string())
            heading = next(widget for widget in descendants(app.stack.get_visible_child())
                           if isinstance(widget, Gtk.Label) and widget.get_text() == 'Налаштування')
            settle()
            brand, = (widget for widget in descendants(app.win)
                      if isinstance(widget, Gtk.Picture) and widget.get_mapped())
            self.assertEqual('UtilityTracker', brand.get_alternative_text())

            def assert_brand_ink(expected, previous):
                settle()
                x, y, w, h = map(round, bounds(brand, app.win))
                pixels = set(capture(app.win, 'sidebar-brand').crop((x, y, x + w, y + h)).getdata())
                self.assertIn(expected, pixels)
                self.assertNotIn(previous, pixels)

            light_ink = (30, 51, 72)
            dark_ink = (248, 249, 251)
            assert_brand_ink(dark_ink, light_ink)
            self.assertTrue(manager.get_dark())
            self.assertEqual('rgb(225,230,237)', heading.get_style_context().get_color().to_string())
            selector.set_selected(1)
            self.assertEqual(Adw.ColorScheme.FORCE_LIGHT, manager.get_color_scheme())
            self.assertFalse(manager.get_dark())
            assert_brand_ink(light_ink, dark_ink)
            self.assertEqual('rgb(41,53,67)', heading.get_style_context().get_color().to_string())
            selector.set_selected(2)
            self.assertEqual(Adw.ColorScheme.FORCE_DARK, manager.get_color_scheme())
            self.assertTrue(manager.get_dark())
            assert_brand_ink(dark_ink, light_ink)
            self.assertEqual('rgb(225,230,237)', heading.get_style_context().get_color().to_string())

            # Reject publication after the replacement contents have been written.
            with patch('ui.appearance.os.replace', side_effect=PermissionError):
                selector.set_selected(1)
            self.assertEqual('Темна', selector.get_selected_item().get_string())
            self.assertEqual(Adw.ColorScheme.FORCE_DARK, manager.get_color_scheme())
            alert = next(widget for widget in descendants(app.stack.get_visible_child())
                         if isinstance(widget, FormFeedback) and widget.get_visible())
            self.assertIn('Не вдалося зберегти тему', alert.get_text())

            # Reset the shared test display to ensure the next app loads its scheme from disk.
            manager.set_color_scheme(system_scheme)
            with patch.object(UtilityTrackerApp, 'install_system_icon'):
                reopened = UtilityTrackerApp(
                    database=Path(directory) / 'other.sqlite', standalone=True,
                )
                reopened.set_application_id(f'{app.get_application_id()}.ThemeReloadTest')
                reopened.register(None)
                reopened.activate()
            self.addCleanup(reopened.win.destroy)
            self.assertEqual(Adw.ColorScheme.FORCE_DARK, manager.get_color_scheme())
            self.click(reopened.btn_settings)
            reopened_selector = self.theme_selector(reopened)
            self.assertEqual('Темна', reopened_selector.get_selected_item().get_string())
            parent_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            reopened_selector.set_selected(0)
            self.assertEqual('Авто (як у системі)', reopened_selector.get_selected_item().get_string())
            self.assertEqual(system_scheme, manager.get_color_scheme())
            reopened_heading = next(widget for widget in descendants(reopened.stack.get_visible_child())
                                    if isinstance(widget, Gtk.Label) and widget.get_text() == 'Налаштування')
            self.assertFalse(manager.get_dark())
            self.assertEqual('rgb(41,53,67)', reopened_heading.get_style_context().get_color().to_string())
            parent_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
            self.assertTrue(manager.get_dark())
            self.assertEqual('rgb(225,230,237)', reopened_heading.get_style_context().get_color().to_string())
            reopened.win.destroy()
            self.click(app.btn_catalogue)
            catalogue = app.catalogue
            catalogue.widget.set_current_page(1)
            provider_page = catalogue.pages['providers']
            forbidden = {'Додати постачальника', 'Додати тип послуги постачальника', 'Новий тариф постачальника'}
            self.assertFalse(forbidden & {w.get_label() for w in descendants(provider_page)
                                          if isinstance(w, Gtk.Button)})
            catalogue.widget.set_current_page(0)
            service_editor = self.open_catalogue_editor(catalogue, catalogue.pages['services'], 'Додати послугу')
            name = next(w.get_mnemonic_widget() for w in descendants(service_editor.window)
                        if isinstance(w, Gtk.Label) and w.get_text() == 'Назва нового постачальника')
            name.set_text('Провайдер')
            self.click(self.catalogue_button(service_editor.window, 'Додати'))
            self.assertEqual((), workflows.list_suppliers())
            self.submit(service_editor, title='Інтернет')
            service, = workflows.list_catalog_services()
            provider, = workflows.list_suppliers()
            catalogue.widget.set_current_page(1)
            rename = self.open_catalogue_editor(catalogue, provider_page, 'Редагувати назву')
            self.assertEqual('Провайдер', rename.text('name'))
            self.submit(rename, name='Мережа')
            self.assertEqual((replace(provider, name='Мережа'),), workflows.list_suppliers())
            self.assertEqual(provider.supplier_id, workflows.list_provider_services()[0].provider_id)
            self.assertIn('Мережа', self.rendered(provider_page))
            tariff = ServiceTariffPlan(
                'internet-tariff', provider.supplier_id, service.catalog_service_id, 'Домашній інтернет',
                (TariffComponentDefinition('monthly', 'Абонплата', ChargeKind.FIXED, '', None,
                                           (TariffRateDefinition('2026-01-01', Decimal('250')),)),),
            )
            workflows.create_service_tariff_plan(tariff)
            self.click(app.btn_catalogue)
            self.assertEqual('catalogue', app.stack.get_visible_child_name())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.assert_single_catalogue_route(app)
            self.assertEqual(Gtk.Align.FILL, app.household_shell.controls['new'].get_halign())
            self.click(app.household_shell.controls['new'])
            editor = app.household_management.dialogs[-1]
            self.addCleanup(editor.window.destroy)
            editor.entries['address'].set_text('Збережена адреса')
            self.click(editor.save)
            self.assertTrue(editor.error.get_visible())
            self.assertEqual('Збережена адреса', editor.entries['address'].get_text())
            editor.entries['name'].set_text('Перша оселя')
            self.click(editor.save)
            household, = workflows.list_households()
            self.assertEqual(('Перша оселя', 'Збережена адреса'), (household.name, household.address))
            self.assertEqual(household.household_id, self.shell_selector(app).get_selected_key())
            self.assertFalse(editor.window.get_visible())
            self.assertEqual((), workflows.list_services())
            self.assertEqual((tariff,), workflows.list_service_tariff_plans())
            self.click(app.btn_catalogue)
            app.catalogue.widget.set_current_page(2)
            self.assertIn('Абонплата: 250 грн/місяць', self.rendered(app.catalogue.pages['tariffs']))
            tariff_page = catalogue.pages['tariffs']
            self.assertNotIn('Спільні тарифні плани', {w.get_label() for w in descendants(tariff_page)
                                                      if isinstance(w, Gtk.Button)})
            self.click(self.catalogue_button(tariff_page, 'Відкрити тариф'))
            dated = self.open_catalogue_editor(catalogue, tariff_page, 'Змінити тариф')
            self.submit(dated, date='2026-03-01', monthly='255')
            saved, = workflows.list_service_tariff_plans()
            self.assertEqual(Decimal('255'), saved.components[0].rates[-1].value)

            self.exercise_catalogue_subscription_and_meter(app, database, provider.supplier_id, service.catalog_service_id)

    def test_first_household_from_empty_database_to_readings_and_payment(self):
        from ui.form_style import FormSection

        database = Path(self.enterContext(TemporaryDirectory())) / 'first-billing.sqlite'
        now = datetime(2026, 2, 21)
        month = '2026-02'
        self.assertFalse(database.exists())

        def build(*, database, clock):
            return build_desktop_application(database=database, clock=lambda: now)

        with (patch.object(UtilityTrackerApp, 'install_system_icon'),
              patch.object(UtilityTrackerApp, '_build_desktop', side_effect=build)):
            app = UtilityTrackerApp(database=database, standalone=True)
            app.set_application_id(f'{app.get_application_id()}.FirstBillingTest')
            app.register(None)
            app.activate()
        self.addCleanup(app.win.destroy)
        workflow = app.workflows
        assert workflow is not None
        self.assertTrue(database.is_file())
        self.assertEqual((), workflow.list_households())
        self.assertEqual((), workflow.list_catalog_services())
        self.assertEqual((), workflow.list_suppliers())
        self.assertEqual((), workflow.list_service_tariff_plans())

        def labelled(root, kind, caption):
            matches = [widget for widget in descendants(root)
                       if isinstance(widget, kind) and widget.get_label() == caption]
            self.assertEqual(1, len(matches), f'Expected one {kind.__name__} labelled {caption!r}')
            return matches[0]

        def button(root, caption):
            return labelled(root, Gtk.Button, caption)

        def field(root, caption):
            return labelled(root, Gtk.Label, caption).get_mnemonic_widget()

        def dialog(title):
            windows = [window for window in getattr(Gtk.Window, 'list_toplevels')()
                       if window.get_transient_for() == app.win and window.get_visible() and window.get_title() == title]
            self.assertEqual(1, len(windows), f'Expected dialog {title!r}')
            return windows[0]

        def save_dialog(window, caption):
            self.click(button(window, caption))
            self.assertFalse(window.get_visible(), self.rendered(window))

        self.click(app.household_shell.controls['new'])
        home_editor = dialog('Нова оселя')
        self.fill(field(home_editor, 'Назва оселі'), 'Перша оселя')
        save_dialog(home_editor, 'Додати оселю')
        home, = workflow.list_households()
        self.assertEqual('Перша оселя', home.name)
        self.assertEqual(home.household_id, self.shell_selector(app).get_selected_key())

        catalogue_cases = (
            ('Вода', 'Водоканал', 'Вода за водомірами', 'metered', (
                ('Холодна вода', 'м³', '12.50'), ('Гаряча вода', 'м³', '35.00'),
            )),
            ('Електрика', 'Енергопостачальник', 'Три зони', 'metered', (
                ('День', 'кВт·год', '4.32'), ('Ніч', 'кВт·год', '2.16'), ('Пік', 'кВт·год', '6.48'),
            )),
            ('Інтернет', 'Інтернет-провайдер', 'Домашній інтернет', 'fixed', (
                ('Абонплата', '', '250.00'),
            )),
            ('Опалення', 'Теплопостачальник', None, 'monthly_amount', ()),
        )
        self.click(app.btn_catalogue)
        catalogue_page = app.catalogue.pages['services']
        for title, provider, tariff, _, components in catalogue_cases:
            self.click(button(catalogue_page, 'Додати послугу'))
            service_dialog = dialog('Нова послуга')
            self.fill(field(service_dialog, 'Назва послуги'), title)
            self.fill(field(service_dialog, 'Назва нового постачальника'), provider)
            self.click(button(service_dialog, 'Додати'))
            save_dialog(service_dialog, 'Створити послугу')
            if tariff is not None:
                self.click(button(catalogue_page, 'Новий тариф'))
                tariff_dialog = dialog('Новий тариф')
                self.fill(field(tariff_dialog, 'Назва тарифу'), tariff)
                self.fill(field(tariff_dialog, 'Дата застосування (РРРР-ММ-ДД)'), f'{month}-01')
                field(tariff_dialog, 'Кількість складових').set_value(len(components))
                for index, (component, unit, price) in enumerate(components, 1):
                    row = next(widget for widget in descendants(tariff_dialog)
                               if isinstance(widget, FormSection) and widget.get_title() == f'Складова {index}')
                    self.fill(field(row, 'Назва складової'), component)
                    if unit:
                        self.choose(field(row, 'Спосіб розрахунку'), 'metered')
                        self.fill(field(row, 'Одиниця вимірювання'), unit)
                        self.fill(field(row, 'Назва регістра'), component)
                    self.fill(field(row, 'Ціна, грн за одиницю' if unit else 'Ціна, грн/місяць'), price)
                save_dialog(tariff_dialog, 'Створити тариф')
                app.catalogue.widget.set_current_page(0)
                self.drain()
            self.click(button(catalogue_page, 'Назад до послуг'))

        catalogue_ids = {service.title: service.catalog_service_id for service in workflow.list_catalog_services()}
        provider_ids = {provider.name: provider.supplier_id for provider in workflow.list_suppliers()}
        tariff_ids = {plan.name: plan.plan_id for plan in workflow.list_service_tariff_plans()}
        self.assertEqual({'Вода', 'Електрика', 'Інтернет', 'Опалення'}, set(catalogue_ids))
        self.assertEqual({case[1] for case in catalogue_cases}, set(provider_ids))
        self.assertEqual({'Вода за водомірами', 'Три зони', 'Домашній інтернет'}, set(tariff_ids))

        self.click(app.btn_accs)
        accounts = app.accounts
        for index, (title, provider, _, _, _) in enumerate(catalogue_cases, 1):
            personal = self.open(accounts, 'supplier_account')
            self.choose(personal.choices['supplier'], provider_ids[provider])
            self.submit(personal, number=f'TEST-{index}')
            personal_id = next(account.supplier_account_id for account in workflow.list_supplier_accounts()
                               if account.account_number == f'TEST-{index}')
            account = self.open(accounts, 'account')
            self.choose(account.choices['supplier_account'], personal_id)
            self.submit(account, title=f'Рахунок · {title}')
        account_ids = {account.title: account.account_id for account in workflow.list_accounts()}

        registers = (
            ('Холодний водомір', 'м³', (('Холодна вода', '100', '103'),)),
            ('Гарячий водомір', 'м³', (('Гаряча вода', '200', '202'),)),
            ('Тризонний лічильник', 'кВт·год', (('День', '300', '310'), ('Ніч', '400', '404'), ('Пік', '500', '503'))),
        )
        self.click(app.btn_meters)
        meters = app.meters
        sources = {}
        for name, unit, channels in registers:
            meter = self.open(meters, 'named')
            for index, (name_of_register, _, _) in enumerate(channels, 1):
                if index > 1:
                    self.click(button(meter.window, 'Додати регістр'))
                self.fill(meter.entries['register', index], name_of_register)
                self.fill(meter.entries['unit', index], unit)
            self.submit(meter, name=name)
            stream_id = next(record.snapshot.stream.stream_id for record in workflow.list_meters() if record.name == name)
            for index, (name_of_register, _, _) in enumerate(channels, 1):
                sources[name_of_register] = (stream_id, str(index))

        self.click(app.btn_services)
        for title, provider, tariff, method, components in catalogue_cases:
            connection = self.open(app.services, 'new')
            self.fill(connection.entries['month'], month)
            self.choose(connection.choices['service'], catalogue_ids[title])
            self.choose(connection.choices['provider'], provider_ids[provider])
            self.choose(connection.choices['method'], method)
            self.choose(connection.choices['account'], account_ids[f'Рахунок · {title}'])
            if tariff is not None:
                self.choose(connection.choices['plan'], tariff_ids[tariff])
            if method == 'metered':
                for index, (name_of_register, _, _) in enumerate(components, 1):
                    self.choose(connection.choices['source', str(index)], sources[name_of_register])
            self.submit(connection)
        self.assertEqual(set(catalogue_ids), {service.title for service in workflow.list_services()})

        self.click(app.btn_meters)
        for _, _, channels in registers:
            self.choose(meters.streams, sources[channels[0][0]][0])
            install = self.open(meters, 'install')
            for index, (_, opening, _) in enumerate(channels, 1):
                self.fill(install.entries[str(index)], opening)
            self.submit(install)

        now = datetime(2026, 3, 21)
        self.click(app.btn_readings)
        readings = dialog('Зареєструвати показники')
        self.assertEqual(month, field(readings, 'Період (РРРР-ММ):').get_text())
        for _, unit, channels in registers:
            for name_of_register, _, reading in channels:
                self.fill(field(readings, f'{name_of_register} ({unit}):'), reading)
        self.fill(field(readings, 'Сума від постачальника (грн):'), '410.75')
        save_dialog(readings, 'Зберегти')

        expected_totals = {
            'Вода': ('metered', Decimal('107.50'), None),
            'Електрика': ('metered', Decimal('71.28'), None),
            'Інтернет': ('fixed', Decimal('250.00'), None),
            'Опалення': ('monthly_amount', None, Decimal('410.75')),
        }
        with closing(connect(database)) as reopened:
            self.assertEqual({sources[role]: Decimal(reading) for _, _, channels in registers
                              for role, _, reading in channels},
                             {(stream, channel): Decimal(value) for stream, channel, value in reopened.execute(
                                 "SELECT stream_id,channel_id,value FROM metering_episode_values WHERE month=? AND kind='monthly'",
                                 (month,),
                             )})
            self.assertEqual(expected_totals, {
                title: (method, Decimal(calculated) if calculated is not None else None,
                        Decimal(billed) if billed is not None else None)
                for title, method, calculated, billed in reopened.execute(
                    'SELECT title,billing_method,calculated,billed FROM household_charges WHERE household_id=? AND month=?',
                    (home.household_id, month),
                )
            })
            self.assertEqual({
                'Холодна вода': (Decimal('3'), Decimal('37.50')),
                'Гаряча вода': (Decimal('2'), Decimal('70.00')),
                'День': (Decimal('10'), Decimal('43.20')),
                'Ніч': (Decimal('4'), Decimal('8.64')),
                'Пік': (Decimal('3'), Decimal('19.44')),
                'Абонплата': (None, Decimal('250.00')),
            }, {title: (Decimal(quantity) if quantity is not None else None, Decimal(amount))
                for title, quantity, amount in reopened.execute(
                    'SELECT title,quantity,amount FROM household_charge_lines WHERE household_id=? AND month=?',
                    (home.household_id, month),
                )})

        self.click(app.btn_dash)
        for title in expected_totals:
            card = next(widget for widget in descendants(app.dashboard.widget)
                        if widget.has_css_class('dashboard-card') and title in self.rendered(widget).splitlines())
            self.click(button(card, 'Сплатити'))
            save_dialog(dialog(f'Сплатити — {title}'), 'Підтвердити оплату')

        with closing(connect(database)) as reopened:
            payments = reopened.execute('''SELECT h.title,p.account_id,p.amount,p.source_month,p.paid_date
                FROM household_payments p JOIN household_charges h
                  ON h.household_id=p.household_id AND h.month=p.source_month AND h.service_id=p.source_service_id
                WHERE p.household_id=?''', (home.household_id,)).fetchall()
        self.assertCountEqual([
            (title, account_ids[f'Рахунок · {title}'], amount, month, '2026-03-21')
            for title, amount in (('Вода', Decimal('107.50')), ('Електрика', Decimal('71.28')),
                                  ('Інтернет', Decimal('250.00')), ('Опалення', Decimal('410.75')))
        ], [(title, account, Decimal(amount), source, paid) for title, account, amount, source, paid in payments])
        for account in account_ids.values():
            self.assertEqual(Decimal('0'), workflow.account_settlement(account).balance)

    def exercise_catalogue_subscription_and_meter(self, app, database, provider, internet_id):
        workflows = app.workflows
        context = self.workspace(workflows)
        alternate = workflows.create_provider('Інший постачальник').supplier_id
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (provider, alternate), (),
        )
        plan = ServiceTariffPlan(
            'water-tariff', provider, 'water', 'Вода за показниками',
            (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', 'volume',
                                       (TariffRateDefinition('2026-02-01', Decimal('2')),)),),
            (TariffMeasurementRole('volume', 'Обсяг', 'м³'),),
        )
        workflows.create_service_tariff_plan(plan)
        personal = workflows.create_supplier_account(context, provider, 'H-101')
        account = workflows.create_account(context, 'Оплата H-101', personal.supplier_account_id)
        other_personal = workflows.create_supplier_account(context, alternate, 'H-202')
        other_account = workflows.create_account(context, 'Оплата H-202', other_personal.supplier_account_id)

        def facts():
            with closing(connect(database)) as conn:
                return tuple(line for line in conn.iterdump() if 'household_workspace_state' not in line)

        def open_editor(page, key):
            editor = self.open(page, key)
            self.addCleanup(editor.window.destroy)
            return editor

        self.click(app.btn_meters)
        meters = app.meters
        before = facts()
        cancelled = open_editor(meters, 'named')
        self.fill(cancelled.entries['name'], 'Скасований')
        cancelled.window.destroy()
        self.assertEqual(before, facts())

        identities = []
        for _ in range(2):
            meter = open_editor(meters, 'named')
            self.fill(meter.entries['name'], 'Водомір')
            self.fill(meter.entries[('unit', 1)], 'м³')
            self.click(meter.save)
            self.assertFalse(meter.window.get_visible())
            identities.append(meters.streams.get_selected_key())
        self.assertEqual(2, len(set(identities)))
        self.assertEqual({'Водомір'}, {meter.name for meter in workflows.list_meters()})
        self.assertTrue(all(not meter.snapshot.episodes for meter in workflows.list_meters()))
        self.assertEqual((), workflows.list_services())

        def selected_caption(control):
            return control.get_model().get_string(control.get_selected())

        captions = {}
        for identity in identities:
            self.choose(meters.streams, identity)
            captions[identity] = selected_caption(meters.streams)
        self.assertEqual(2, len(set(captions.values())))
        self.assertTrue(all('Водомір' in caption for caption in captions.values()))

        self.click(app.btn_services)
        before = facts()
        cancelled = open_editor(app.services, 'new')
        self.choose(cancelled.choices['service'], 'water')
        cancelled.window.destroy()
        self.assertEqual(before, facts())

        editor = open_editor(app.services, 'new')
        self.choose(editor.choices['service'], 'water')
        self.choose(editor.choices['provider'], alternate)
        self.assertFalse(editor.choices['plan'].set_selected_key(plan.plan_id))
        self.assertFalse(editor.choices['account'].set_selected_key(account.account_id))
        self.choose(editor.choices['provider'], provider)
        self.assertFalse(editor.choices['account'].set_selected_key(other_account.account_id))
        self.choose(editor.choices['submission'], other_personal.supplier_account_id)
        self.choose(editor.choices['account'], account.account_id)
        self.choose(editor.choices['plan'], plan.plan_id)
        source_key = ('source', 'volume')
        self.fill(editor.entries['month'], '2026-02')
        self.click(editor.save)
        self.assertTrue(editor.error.get_visible())
        self.assertEqual(before, facts())
        for identity, caption in captions.items():
            self.choose(editor.choices[source_key], (identity, '1'))
            self.assertIn(caption, selected_caption(editor.choices[source_key]))
        self.choose(editor.choices['method'], 'fixed')
        self.assertFalse(editor.choices['plan'].set_selected_key(plan.plan_id))
        self.assertNotIn(source_key, editor.choices)
        self.choose(editor.choices['method'], 'metered')
        self.assertEqual('', editor.choices[source_key].get_selected_key())
        self.choose(editor.choices[source_key], (identities[1], '1'))
        self.fill(editor.entries['month'], '2026-13')
        self.click(editor.save)
        self.assertTrue(editor.error.get_visible())
        self.assertEqual(before, facts())
        self.fill(editor.entries['month'], '2026-03')
        self.click(editor.save)
        self.assertIn('поточний', editor.error.get_text())
        self.assertEqual('2026-03', editor.text('month'))
        self.assertEqual(before, facts())
        self.fill(editor.entries['month'], '2026-02')
        self.click(editor.save)
        self.assertFalse(editor.window.get_visible())
        subscription, = workflows.list_services()
        resolved = workflows.resolve_service(subscription.service_id, '2026-02')
        self.assertEqual(account.account_id, resolved.assignment.account_id)
        self.assertEqual(plan.plan_id, resolved.assignment.plan_id)
        self.assertEqual(other_personal.supplier_account_id, resolved.assignment.submission_supplier_account_id)
        bindings = resolved.measurement_bindings
        assert bindings is not None
        self.assertEqual((identities[1], '1'), (bindings[0].sources[0].stream_id, bindings[0].sources[0].channel_id))
        self.assertEqual('services', app.stack.get_visible_child_name())
        self.assertIn('Вода', self.rendered(app.services.widget))
        self.assertEqual(2, len(workflows.list_meters()))
        self.assertTrue(all(not meter.snapshot.episodes for meter in workflows.list_meters()))

        monthly = open_editor(app.services, 'new')
        self.choose(monthly.choices['service'], internet_id)
        self.assertFalse(monthly.choices['provider'].set_selected_key(alternate))
        self.choose(monthly.choices['provider'], provider)
        self.choose(monthly.choices['method'], 'monthly_amount')
        self.assertIsNone(monthly.choices['plan'].get_selected_key())
        self.fill(monthly.entries['month'], '2026-02')
        self.click(monthly.save)
        internet = next(service for service in workflows.list_services() if service.catalog_service_id == internet_id)
        internet_assignment = workflows.resolve_service(internet.service_id, '2026-02').assignment
        self.assertIsNone(internet_assignment.plan_id)
        self.assertIsNone(internet_assignment.submission_supplier_account_id)
        self.assertIn('Інтернет', self.rendered(app.services.widget))

        self.click(app.btn_meters)
        meters = app.meters
        self.choose(meters.streams, identities[1])
        install = open_editor(meters, 'install')
        self.assertIn(captions[identities[1]], self.rendered(install.box))
        self.assertIn('2026-02', self.rendered(install.box))
        self.fill(install.entries['1'], '10')
        self.click(install.save)
        by_id = {s.stream.stream_id: s for s in workflows.list_streams()}
        self.assertEqual((), by_id[identities[0]].episodes)
        self.assertEqual(Decimal('10'), by_id[identities[1]].episodes[0].opening_values[0].value)
        self.assertIn('Основний (м³): 10', self.rendered(meters.history))

        retained_meter = open_editor(meters, 'named')
        self.fill(retained_meter.entries['name'], 'Прострочений')
        self.fill(retained_meter.entries[('unit', 1)], 'м³')
        self.click(app.btn_services)
        retained = open_editor(app.services, 'new')
        self.choose(retained.choices['service'], internet_id)
        self.choose(retained.choices['method'], 'monthly_amount')
        self.fill(retained.entries['month'], '2026-03')
        other = workflows.create_household(context, 'Друга оселя').household_id
        app._refresh_household_selector()
        self.choose(self.shell_selector(app), other)
        self.choose(self.shell_selector(app), context.household_id)
        before = facts()
        for editor in (retained_meter, retained):
            self.click(editor.save)
            self.assertTrue(editor.error.get_visible())
            self.assertEqual(before, facts())

    def close_pages(self):
        for page in self.pages:
            for editor in page.dialogs:
                editor.window.destroy()
        self.drain()

    def click(self, control):
        self.assertTrue(control.get_sensitive())
        control.emit('clicked')
        self.drain()
        for page in self.pages:
            for owner in [page] + page.dialogs:
                if owner.error.get_text():
                    self.assertTrue(owner.error.get_visible())
                    self.assertTrue(owner.error.get_wrap())
                    self.assertTrue(owner.error.has_css_class('form-error'))

    def choose(self, control, key):
        self.assertTrue(control.set_selected_key(key))
        self.drain()

    def fill(self, entry, value):
        entry.set_text(value)

    def rendered(self, widget):
        if isinstance(widget, Gtk.Label):
            return widget.get_text()
        return '\n'.join(w.get_text() for w in descendants(widget) if isinstance(w, Gtk.Label))

    def find_button(self, widget, caption):
        root = widget.get_root()
        if isinstance(root, Gtk.Window):
            widget = root
        return next(w for w in descendants(widget) if isinstance(w, Gtk.Button) and w.get_label() == caption)

    def make_period_dialog(self, form):
        from ui.period_form import GtkPeriodForm
        def submit(command):
            self.workflow.submit_period(command)
        return GtkPeriodForm(form, submit, lambda: None)

    def entry_text(self, entry):
        return entry.get_text()

    def control_enabled(self, control):
        return control.get_sensitive()

    def test_native_financial_validation_recovery(self):
        from contextlib import ExitStack

        from core.payments import PaymentAmountChoice
        from ui.billing_forms import GtkBilledForm, GtkPaymentForm
        from ui.ledger_forms import (
            GtkPaymentCancellationForm,
        )
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        service = self.services[self.a].service_id
        forms = []
        def capture(constructor):
            def create(*args):
                form = constructor(*args)
                forms.append(form)
                return form
            return create
        with ExitStack() as stack:
            for constructor in (GtkBilledForm, GtkPaymentForm, GtkPaymentCancellationForm):
                stack.enter_context(patch('app_gtk.' + constructor.__name__, side_effect=capture(constructor)))
            errors = stack.enter_context(patch.object(app, 'show_error_dialog'))
            stack.enter_context(patch.object(app, 'show_success_dialog'))
            def open_form(kind):
                if kind == 'payment':
                    app.on_pay_clicked('2026-01', service)
                elif kind == 'billed':
                    app.on_enter_billed_clicked('2026-01', service)
                elif kind == 'payment_cancel':
                    app.on_cancel_payment_clicked('2026-01', service)
                form = forms[-1]
                captions = {'payment': 'Підтвердити оплату', 'billed': 'Зберегти', 'payment_cancel': 'Скасувати оплату'}
                fields = {name: getattr(form, '_' + name) for name in ('amount', 'reason', 'period') if hasattr(form, '_' + name)}
                if kind == 'payment':
                    fields['amount'] = form._custom_entry
                if kind == 'billed':
                    fields['amount'] = form._entry
                window = form.widget.get_root()
                self.addCleanup(window.destroy)
                result = {'fields': fields, 'submit': self.find_button(form.widget, captions[kind]), 'visible': window.get_visible}
                if kind == 'payment':
                    result.update(custom=lambda: form._option_buttons[PaymentAmountChoice.CUSTOM].set_active(True), selected=lambda: form._option_buttons[PaymentAmountChoice.CUSTOM].get_active())
                return result
            self.exercise_native_skip_recovery(lambda caption: self.click(self.find_button(app.dashboard.widget, caption)), errors)
            self.exercise_native_financial_recovery(open_form, errors)

    def test_native_saved_role_report_clipboard(self):
        from unittest.mock import Mock
        household, service, account, plan = self.saved_role_fixture()
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.household_shell.refresh()
        self.choose(app.household_shell.selector, household)
        effects = Mock()
        app.effects = effects
        def observe():
            before = self.native_facts()
            app.open_dashboard_details('2026-01')
            text = self.rendered(app.details.widget)
            for literal in ('Ніч', 'День', '100', '250', '50.00'):
                self.assertIn(literal, text)
            self.assertNotIn('999', text)
            from ui.reporting_forms import GtkQuickReport
            reports = []
            def capture(*args):
                report = GtkQuickReport(*args)
                reports.append(report)
                return report
            with patch('app_gtk.GtkQuickReport', side_effect=capture):
                app.show_report_modal('2026-01')
            report = reports[-1]
            window = report.widget.get_root()
            self.addCleanup(window.destroy)
            effects.copy.reset_mock()
            self.click(self.find_button(report.widget, 'Копіювати'))
            effects.copy.assert_called_once_with('RPT-1 100 250')
            self.assertEqual(before, self.native_facts())
        observe()
        self.change_saved_role_configuration(household, service, account, plan)
        self.restart_role_workflow(household)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.effects = effects
        observe()

    def test_native_retained_navigation_and_clipboard(self):
        from unittest.mock import Mock

        from ui.reporting_forms import GtkQuickReport
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.history.refresh()
        buttons = [
            self.find_button(app.dashboard.widget, 'Детально'),
            self.find_button(app.dashboard.widget, 'Швидкий звіт'),
            self.find_button(app.history.widget, 'Детально'),
            self.find_button(app.history.widget, self.workflow.history().export_label),
        ]
        buttons.append(next(b for b in descendants(app.dashboard.widget) if isinstance(b, Gtk.Button) and b.get_tooltip_text() == 'Копіювати суму'))
        app.effects = Mock()
        reports = []
        def capture(*args):
            report = GtkQuickReport(*args)
            reports.append(report)
            return report
        with patch('app_gtk.GtkQuickReport', side_effect=capture), patch.object(app, 'show_error_dialog') as errors:
            app.show_report_modal('2026-01')
            copy = next(b for b in descendants(reports[-1].widget) if isinstance(b, Gtk.Button))
            self.click(copy)
            app.effects.copy.assert_called_once_with('110')
            for transition in ('b', 'a', 'reselect'):
                if transition == 'reselect':
                    self.workflow.select_household(self.a)
                else:
                    self.choose(app.household_shell.selector, self.b if transition == 'b' else self.a)
                before = self.native_facts()
                route = app.stack.get_visible_child_name()
                count = len(cast(Any, Gtk.Window).get_toplevels())
                app.effects.copy.reset_mock()
                for button in buttons + [copy]:
                    copy.set_label('Копіювати')
                    errors.reset_mock()
                    self.click(button)
                    errors.assert_called_once()
                    self.assertEqual(route, app.stack.get_visible_child_name())
                    self.assertEqual(count, len(cast(Any, Gtk.Window).get_toplevels()))
                    self.assertEqual('Копіювати', copy.get_label())
                    app.effects.copy.assert_not_called()
                    self.assertEqual(before, self.native_facts())
            self.workflow.select_household(self.b)
            app.refresh_dashboard()
            self.click(self.find_button(app.dashboard.widget, 'Детально'))
            self.assertIn('87.00', self.rendered(app.details.widget))
            app.show_report_modal('2026-01')
            fresh = next(b for b in descendants(reports[-1].widget) if isinstance(b, Gtk.Button))
            self.click(fresh)
            app.effects.copy.assert_called_once_with('107')
        for window in list(cast(Any, Gtk.Window).get_toplevels()):
            if window != app.win:
                window.destroy()

    def test_native_retained_history_authority(self):
        from tests.parity.history_cases import StubHistoryWorkflow
        from ui.history import GtkHistory

        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        pages = []
        def render(screen, callbacks):
            page = GtkHistory(StubHistoryWorkflow(screen), callbacks)
            pages.append(page)
            page.refresh()
            return self.find_button(page.widget, 'Детально')
        with patch.object(app, 'show_error_dialog') as errors, patch.object(app, 'open_history_details', wraps=app.open_history_details) as opened:
            self.exercise_retained_history_authority(render, app.open_retained_history_details, errors, lambda: (app.stack.get_visible_child_name(), app.details_origin))
            opened.assert_called_once_with('2026-01')
            self.assertIn('123.00', self.rendered(app.details.widget))

    def test_native_period_validation_recovery(self):
        from ui.period_form import GtkPeriodForm
        self.prepare_native_recovery()
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        forms = []
        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form
        with patch('app_gtk.GtkPeriodForm', side_effect=capture), patch.object(app, 'show_error_dialog') as errors, patch.object(app, '_apply_refreshes', wraps=app._apply_refreshes) as refreshed:
            app.show_readings_entry_dialog('2026-02')
            self.exercise_native_period_recovery(forms[-1], lambda: errors.called, lambda: refreshed.called)

    def test_shell_creation_selection_and_stale_service_creation(self):
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.choose(app.household_shell.selector, app.household_shell.MANAGEMENT)
        self.click(app.household_management.controls['new'])
        editor = app.household_management.dialogs[-1]
        editor.entries['address'].set_text('Synthetic')
        self.click(editor.save)
        self.assertTrue(editor.error.get_visible())
        self.assertEqual('Synthetic', editor.entries['address'].get_text())
        editor.entries['name'].set_text('C')
        self.click(editor.save)
        created = next(h for h in self.workflow.list_households() if h.name == 'C')
        self.assertEqual('household-management', app.stack.get_visible_child_name())
        self.assertEqual(self.a, self.workflow.context.household_id)
        self.assertIn(created.household_id, self.shell_selector(app)._keys)
        self.choose(app.household_shell.selector, self.a)
        self.click(app.btn_services)
        retained = self.open(app.services, 'new')
        self.choose(retained.choices['preset'], 'water')
        self.choose(retained.choices['account'], self.accounts[self.a].account_id)
        self.choose(retained.choices['plan'], self.plan.plan_id)
        retained.entries['title'].set_text('Stale')
        retained.entries['month'].set_text('2026-02')
        self.click(retained.save)
        self.choose(app.household_shell.selector, created.household_id)
        self.click(retained.save)
        self.assertTrue(retained.error.get_text())
        self.assertEqual((), self.workflow.list_services())
        retained.window.destroy()
        self.choose(app.household_shell.selector, self.a)
        self.assertEqual(self.a, self.workflow.context.household_id)

    def test_empty_month_shell_save_and_stale_dialog(self):
        from ui.period_form import GtkPeriodForm
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.choose(app.household_shell.selector, app.household_shell.MANAGEMENT)
        self.click(app.household_management.controls['new'])
        self.submit(app.household_management.dialogs[-1], name='Empty')
        household = next(h.household_id for h in self.workflow.list_households() if h.name == 'Empty')
        self.choose(app.household_shell.selector, household)
        forms = []
        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form
        with patch('app_gtk.GtkPeriodForm', side_effect=capture):
            app.show_readings_entry_dialog('2026-02')
            self.assertEqual({}, forms[-1]._entries)
            self.click(forms[-1]._save)
            self.assert_empty_month_facts(household, True)
            app.show_readings_entry_dialog('2026-02')
            self.assertFalse(forms[-1]._save.get_sensitive())
            app.show_readings_entry_dialog('2026-03')
            retained = forms[-1]
            self.choose(app.household_shell.selector, self.b)
            errors = []
            with patch.object(app, 'show_error_dialog', side_effect=lambda *args: errors.append(args)):
                self.click(retained._save)
            self.assertTrue(errors)
            self.assertFalse(retained._save.get_sensitive())
            self.assertEqual(0, self.conn.execute("SELECT count(*) FROM household_periods WHERE month='2026-03'").fetchone()[0])

    def test_old_persisted_selection_keeps_shell_neutral_until_choice(self):
        from application.composition import build_desktop_workflow

        self.conn.execute("UPDATE household_workspace_state SET workspace_kind='legacy', household_id=NULL")
        self.conn.commit()
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        selector = self.shell_selector(app)
        self.assertIsNone(selector.get_selected_key())
        self.assertNotIn('', selector._keys)
        self.assertFalse(app.btn_readings.get_sensitive())
        self.assertIn('Оберіть оселю', app.dashboard_warning.get_label())
        self.choose(selector, self.a)
        self.assertTrue(app.btn_readings.get_sensitive())
        self.assertEqual(self.a, self.workflow.context.household_id)

    def test_sidebar_bundled_symbolic_route_images(self):
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.win.present()
        self.drain()
        buttons = dict(zip(('dashboard','history','catalogue','accounts','meters','services'),
                           (app.btn_dash,app.btn_hist,app.btn_catalogue,app.btn_accs,app.btn_meters,app.btn_services)))
        for route, button in buttons.items():
            self.click(button)
            self.assertEqual(route, app.stack.get_visible_child_name())
            for key, candidate in buttons.items():
                image = candidate.get_child().get_first_child()
                self.assertIsInstance(image, Gtk.Image)
                self.assertEqual(18, image.get_pixel_size())
                self.assertTrue(image.get_paintable().is_symbolic())
                self.assertEqual(key == route, candidate.has_css_class('sidebar-button-active'))
        app.switch_tab('dashboard')
        app.show_details_view('2026-01')
        self.assertEqual(['history'], [key for key, button in buttons.items() if button.has_css_class('sidebar-button-active')])
        app.close_details()
        self.assertTrue(app.btn_dash.has_css_class('sidebar-button-active'))

    def test_real_shell_navigation_destinations_scoped_reports_and_locked_month(self):
        # January is saved for both households. In March, February's missing
        # endpoint triggers a reminder while the dashboard still shows January.
        workflow = build_desktop_workflow(
            self.store.connection_factory, clock=lambda: datetime(2026, 3, 21),
        )
        workflow.select_household(self.a)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        for key in ('accounts', 'catalogue', 'meters', 'services', 'history', 'dashboard'):
            self.click(getattr(app, {'accounts': 'btn_accs', 'catalogue': 'btn_catalogue', 'meters': 'btn_meters', 'services': 'btn_services', 'history': 'btn_hist', 'dashboard': 'btn_dash'}[key]))
            self.assertEqual(key, app.stack.get_visible_child_name())
        dashboard_text = self.rendered(app.dashboard.widget)
        self.assertIn('Потрібні показники', dashboard_text)
        self.assertIn('Water: потрібні показники за 2026-02', dashboard_text)
        self.assertIn('Показник: 110', dashboard_text)
        self.assertIn('Особовий рахунок: same text', dashboard_text)
        self.assertIn('0.00 грн', self.rendered(app.history.widget))
        app.show_details_view('2026-01')
        self.assertIn('123.00', self.rendered(app.details.widget))
        from ui.period_form import GtkPeriodForm
        locked = GtkPeriodForm(workflow.period_form('2026-01'), lambda _c: self.fail('Locked fields submitted'), lambda: None)
        self.assertFalse(locked._save.get_sensitive())
        from ui.reporting_forms import GtkExportForm, GtkQuickReport
        copied = []
        report = GtkQuickReport(workflow.quick_report('2026-01'), copied.append)
        copy = next(w for w in descendants(report.widget) if isinstance(w, Gtk.Button))
        self.click(copy)
        self.assertEqual(['110'], copied)
        form = workflow.export_form()
        exports = []
        export = GtkExportForm(form, lambda c: exports.append(workflow.build_export(c)), lambda: None)
        self.click(self.find_button(export.widget, form.export_label))
        self.assertEqual(1, len(exports))
        self.assertEqual(self.a, exports[0].workbook['Про експорт']['B4'].value)
        self.assertEqual(123, exports[0].workbook['Періоди']['B5'].value)
        self.assertEqual(110, exports[0].workbook['Показники']['F5'].value)
        self.choose(app.household_shell.selector, self.b)
        app.show_details_view('2026-01')
        self.assertIn('87.00', self.rendered(app.details.widget))
        self.assertNotIn('123.00', self.rendered(app.details.widget))

    def test_stale_retained_dashboard_action(self):
        from application.desktop_contract import ActionKey
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        errors = []
        with patch.object(app, 'show_error_dialog', side_effect=lambda _t, message: errors.append(message)):
            action = next(a for c in self.workflow.dashboard().cards for a in c.actions if a.key is ActionKey.SKIP)
            retained = self.find_button(app.dashboard.widget, action.label)
            self.choose(app.household_shell.selector, self.b)
            self.click(retained)
            self.assertTrue(errors)

    def test_initial_absence_provider_bill_payment_and_stale_financial_forms(self):
        from core.metering import MeasurementChannel
        from core.payments import PaymentAmountChoice
        from ui.billing_forms import GtkBilledForm, GtkPaymentForm
        context = self.workflow.context
        stream = self.workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),))
        identity = stream.stream.stream_id
        service = self.workflow.create_service(context, 'water', 'Absent meter', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', identity, 'main'), ('drainage', identity, 'main')))
        meters = self.make_page('meters')
        self.choose(meters.streams, identity)
        self.click(meters.controls['absent'])
        self.assertIn('Лічильника немає', self.rendered(meters.state))
        from ui.period_form import GtkPeriodForm
        form = self.workflow.period_form('2026-02')
        def submit_period(command):
            self.workflow.submit_period(command)
        period = GtkPeriodForm(form, submit_period, lambda: None)
        for group in form.groups:
            for field in group.fields:
                if field.editable:
                    period._entries[field.key].set_text('115')
        self.click(period._save)
        def submit_billed(command):
            self.workflow.submit_billed(command)
        billed = GtkBilledForm(self.workflow.billed_form('2026-02', service.service_id), submit_billed, lambda: None)
        billed._entry.set_text('42')
        self.click(self.find_button(billed.widget, 'Зберегти'))
        def submit_payment(command):
            self.workflow.submit_payment(command)
        payment = GtkPaymentForm(self.workflow.payment_form('2026-02', service.service_id), submit_payment, lambda: None)
        payment._option_buttons[PaymentAmountChoice.CUSTOM].set_active(True)
        payment._custom_entry.set_text('42')
        self.click(next(w for w in descendants(payment.widget) if isinstance(w, Gtk.Button) and w.get_label() == 'Підтвердити оплату'))
        self.assertEqual(Decimal('-186'), self.workflow.account_settlement(self.accounts[self.a].account_id).balance)
        self.assertEqual((), next(s for s in self.workflow.list_streams() if s.stream.stream_id == identity).episodes)

    def make_onboarding(self, workflow, on_complete, on_cancel):
        from ui.onboarding import GtkInitialConfiguration
        return GtkInitialConfiguration(workflow, on_complete, on_cancel)

    def set_checked(self, control):
        control.set_active(True)
        self.drain()

    def observe_native_outputs(self, period):
        from ui.reporting_forms import GtkExportForm, GtkQuickReport

        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.click(app.btn_hist)
        self.click(app.btn_dash)
        app.show_details_view(period)
        copied, exports = [], []
        report = GtkQuickReport(self.workflow.quick_report(period), copied.append)
        for button in descendants(report.widget):
            if isinstance(button, Gtk.Button):
                self.click(button)
        form = self.workflow.export_form()
        export = GtkExportForm(form, lambda command: exports.append(self.workflow.build_export(command)), lambda: None)
        self.click(self.find_button(export.widget, form.export_label))
        return {'dashboard': self.rendered(app.dashboard.widget), 'history': self.rendered(app.history.widget), 'details': self.rendered(app.details.widget), 'report': self.rendered(report.widget), 'copied': copied, 'artifact': exports[0]}

    def test_household_page_action_loader_reveals_repeated_validation(self):
        """Exercise HouseholdPage.add through the real meter binding loader."""
        import time

        from ui.styles import install_application_styles

        page = self.make_page('meters')
        window = Gtk.Window(title='Fixture page validation')
        self.addCleanup(window.destroy)
        install_application_styles(window.get_display())
        window.set_default_size(1024, 350)
        window.set_child(page.widget)
        window.present()

        def settle():
            for _ in range(40):
                self.drain()
                time.sleep(.005)

        settle()
        # A native unselected required control reaches binding's real validation.
        page.services.set_selected(Gtk.INVALID_LIST_POSITION)
        self.drain()
        selected_stream = page.streams.get_selected_key()
        facts = self.native_facts()
        dialogs = len(page.dialogs)
        adjustment = page.widget.get_vadjustment()
        for _ in range(2):
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            settle()
            self.assertGreater(adjustment.get_value(), 0)
            self.click(page.controls['binding'])
            settle()
            self.assertEqual('Оберіть послугу зі стандартним типом', page.error.get_text())
            self.assertTrue(page.error.get_visible())
            self.assertTrue(page.error.get_mapped())
            self.assertTrue(page.error.get_wrap())
            self.assertTrue(page.error.has_css_class('form-error'))
            viewport = page.widget.get_child()
            ok, bounds = page.error.compute_bounds(viewport)
            self.assertTrue(ok)
            self.assertGreaterEqual(bounds.get_y(), 0)
            self.assertLessEqual(bounds.get_y() + bounds.get_height(), viewport.get_height())
            self.assertEqual(Gtk.INVALID_LIST_POSITION, page.services.get_selected())
            self.assertEqual(selected_stream, page.streams.get_selected_key())
            self.assertEqual(dialogs, len(page.dialogs))
            self.assertEqual(facts, self.native_facts())

    def test_embedded_accounts_tariffs_have_one_scroll_owner_and_transient_editors(self):
        from tests.gtk_layout_polish_conformance import (
            allocate_stack,
            bounds,
            exact_stack_host,
        )

        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window(title='Synthetic single scroll regression')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.stack.set_transition_duration(0)
        exact_stack_host(app)
        empty = self.store.create_household('Synthetic empty embedding').household_id
        retained_boxes = {}
        for selected in (self.a, self.b, self.a, empty, self.a):
            self.choose(app.household_shell.selector, selected)
            self.click(app.btn_accs)
            adapter = app.accounts
            for _ in range(2):
                adapter.refresh()
                if 'accounts' in retained_boxes:
                    self.assertIs(retained_boxes['accounts'], adapter.box)
                retained_boxes['accounts'] = adapter.box
                self.assertIs(adapter.box.get_ancestor(Gtk.ScrolledWindow), adapter.widget)
                self.assertIsNone(adapter.widget.get_parent().get_ancestor(Gtk.ScrolledWindow))
                for width in (450, 760):
                    allocate_stack(self, app, width)
                    x, y, _, _ = bounds(adapter.box, app.stack)
                    self.assertEqual((24, 24), (x, y))
            app.catalogue.widget.set_current_page(2)
            self.click(app.btn_catalogue)
            host = app.catalogue.pages['tariffs']
            scroll = host.get_first_child()
            self.assertIsInstance(scroll, Gtk.ScrolledWindow)
            self.assertIsNone(scroll.get_parent().get_ancestor(Gtk.ScrolledWindow))
            self.assertEqual([scroll], [w for w in descendants(host) if isinstance(w, Gtk.ScrolledWindow)])
        shared = self.open_shared_plans(app)
        editor = self.open(shared, 'new')
        self.assertIs(editor.window.get_transient_for(), app.win)
        self.choose(editor.choices['preset'], 'water')
        self.submit(editor, name='Synthetic embedded shared plan')
        self.assertIn('Synthetic embedded shared plan', self.rendered(shared.widget))
        for route, command, key in (('accounts', app.btn_accs, 'supplier'),
                                    ('meters', app.btn_meters, 'binding')):
            self.click(command)
            page = getattr(app, route)
            editor = self.open(page, key)
            self.addCleanup(editor.window.destroy)
            self.assertIs(editor.window.get_transient_for(), app.win)
            if route == 'accounts':
                editor.entries['name'].set_text('Synthetic embedded supplier')
                self.click(editor.save)
                self.assertEqual('', editor.error.get_text())
                self.assertIn('Synthetic embedded supplier', [supplier.name for supplier in self.workflow.list_suppliers()])
            editor.window.destroy()

    def test_hidden_open_feedback_has_one_header_card_gap(self):
        from tests.gtk_form_style_conformance import settle
        from ui.form_style import content_card, show_error
        from ui.households import HouseholdPage
        for width in (450, 760):
            page = HouseholdPage(cast(DesktopWorkflows, self.workflow), lambda: None)
            page.start('Оселя')
            card = content_card()
            card.append(Gtk.Label(label='Запис'))
            page.box.append(card)
            window = Gtk.Window(default_width=width, default_height=400)
            window.set_child(page.widget)
            window.present()
            try:
                settle()
                heading = page.box.get_first_child()
                def gap():
                    a = heading.compute_bounds(page.box)[1]
                    b = card.compute_bounds(page.box)[1]
                    return round(b.get_y() - a.get_y() - a.get_height())
                self.assertEqual(24, gap())
                for _ in range(2):
                    show_error(page.error, 'Повторна помилка')
                    settle()
                    self.assertTrue(page.content.get_visible())
                    page.error.set_text('')
                    settle()
                    self.assertFalse(page.content.get_visible())
                    self.assertEqual(24, gap())
                identity = Gtk.Label(label='Оселя: synthetic')
                page.content.append(identity)
                self.assertTrue(page.content.get_visible())
                identity.set_visible(False)
                self.assertFalse(page.content.get_visible())
                identity.set_visible(True)
                page.content.remove(identity)
                self.assertFalse(page.content.get_visible())
            finally:
                window.destroy()

    def test_realized_form_routes_geometry_and_dynamic_surfaces(self):
        """Falsify presentation omissions through realized fixture destinations."""
        import os
        import subprocess
        import time
        from pathlib import Path

        from gi.repository import Gdk, GdkX11, Graphene

        from ui.styles import install_application_styles
        provider = install_application_styles(Gdk.Display.get_default())
        errors = []
        provider.connect('parsing-error', lambda _p, _section, error: errors.append(str(error)))
        self.assertEqual([], errors)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window(title='Fixture form matrix')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        def settle():
            for _ in range(55):
                self.drain()
                time.sleep(.005)
        def observe(window, name, size=None):
            if size is None and window is not app.win:
                size = (1024, 700)
            if size:
                window.set_default_size(*size)
            window.present()
            settle()
            if size:
                self.assertEqual(size, (window.get_width(), window.get_height()), name)
            for widget in descendants(window):
                if widget.get_mapped() and isinstance(widget, (Gtk.Entry, Gtk.DropDown, Gtk.Button)):
                    self.assertLessEqual(widget.get_width(), window.get_width(), name)
            capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
            if capture:
                surface = window.get_surface()
                xid = GdkX11.X11Surface.get_xid(surface)
                subprocess.run(['import', '-window', str(xid), str(Path(capture) / (name + '.png'))], check=True)
                if name.startswith(('tariff-preview', 'account-finance')):
                    adjustment = window.get_child().get_vadjustment()
                    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                    settle()
                    subprocess.run(['import', '-window', str(xid), str(Path(capture) / (name + '-detail.png'))], check=True)
        for size in ((1024, 700), (1200, 800)):
            self.choose(app.household_shell.selector, self.b)
            self.click(app.btn_meters)
            observe(app.win, f'household-metering-{size[0]}', size)
            sidebar = app.btn_dash.get_parent()
            self.assertIsNone(sidebar.get_ancestor(Gtk.ScrolledWindow))
            previous_bottom = 0
            for control in (app.btn_dash, app.btn_hist, app.btn_accs, app.btn_meters, app.btn_services,
                            app.btn_catalogue, app.household_shell.widget, sidebar.get_last_child()):
                ok, point = control.compute_point(app.win, Graphene.Point())
                self.assertTrue(ok)
                self.assertGreaterEqual(point.y, previous_bottom)
                self.assertLessEqual(point.y + control.get_height(), app.win.get_height())
                previous_bottom = point.y + control.get_height()
            for control in (app.btn_dash, app.btn_hist, app.btn_catalogue, app.btn_accs, app.btn_meters, app.btn_services):
                icon = control.get_child().get_first_child()
                self.assertEqual(18, icon.get_pixel_size())
                self.assertTrue(icon.get_paintable().is_symbolic())
            self.assertTrue(app.btn_meters.has_css_class('sidebar-button-active'))
            self.choose(app.household_shell.selector, self.a)
            for button, route in ((app.btn_meters, 'meters'), (app.btn_services, 'services'), (app.btn_accs, 'accounts'), (app.btn_catalogue, 'catalogue')):
                self.click(button)
                self.assertEqual(route, app.stack.get_visible_child_name())
                observe(app.win, f'household-{route}-{size[0]}', size)
        self.choose(app.household_shell.selector, self.a)
        self.click(app.btn_services)
        page = app.services
        service_id = self.services[self.a].service_id
        for key in ('new', (service_id, 'assignment'), (service_id, 'disable'), (service_id, 'resume'), (service_id, 'defaults'), (service_id, 'history')):
            editor = self.open(page, key)
            observe(editor.window, 'service-' + (key if isinstance(key, str) else key[1]))
            editor.window.destroy()
        self.click(app.btn_accs)
        page = app.accounts
        for key in ('supplier', 'supplier_account', 'account', self.accounts[self.a].account_id):
            editor = self.open(page, key)
            if key == self.accounts[self.a].account_id:
                editor.entries['month'].set_text('2026-01')
                self.click(editor.save)
                self.assertIn('amount', editor.entries)
            observe(editor.window, 'account-' + ('finance' if key == self.accounts[self.a].account_id else key))
            if key == self.accounts[self.a].account_id:
                observe(editor.window, 'account-finance-1200', (1200, 800))
            editor.window.destroy()
        tariffs = self.open_shared_plans(app)
        for action in ('Скасувати попередній перегляд', 'Лише зберегти ставки', 'Скоригувати всі показані нарахування'):
            editor = self.open(tariffs, self.plan.plan_id)
            editor.entries['effective_date'].set_text('2026-01-01')
            for key, value in (('supply', '11'), ('drainage', '2'), ('subscription', '3')):
                editor.entries[key].set_text(value)
            self.click(self.find_button(editor.box, 'Попередній перегляд'))
            self.assertIn('Поточний місяць', self.rendered(editor.box))
            observe(editor.window, 'tariff-preview-' + str(len(tariffs.dialogs)))
            self.click(self.find_button(editor.box, action))
            self.assertEqual('', editor.error.get_text())
        self.click(app.btn_meters)
        meters = app.meters
        binding = self.open(meters, 'binding')
        observe(binding.window, 'household-meter-binding')
        binding.window.destroy()
        removal = self.open(meters, 'remove')
        observe(removal.window, 'household-meter-removal')
        for entry in removal.entries.values():
            entry.set_text('120')
        self.click(removal.save)
        self.assertEqual('', removal.error.get_text())
        installation = self.open(meters, 'install')
        observe(installation.window, 'household-meter-installation')
        installation.window.destroy()

    def test_catalogue_provider_and_shared_actions_follow_workspace_context(self):
        with self.conn:
            self.conn.execute('DELETE FROM household_workspace_state')
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        app = self.build_test_shell()
        self.assert_single_catalogue_route(app)
        self.assertIsNone(self.workflow.context.household_id)
        self.click(app.btn_catalogue)
        catalogue = app.catalogue
        catalogue.widget.set_current_page(1)
        providers = catalogue.pages['providers']
        tariff_page = catalogue.pages['tariffs']
        create = self.open_catalogue_editor(catalogue, providers, 'Додати постачальника')
        self.submit(create, name='Neutral provider')
        provider = next(p for p in self.workflow.list_suppliers() if p.name == 'Neutral provider')
        service = self.workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('overlap', 'Overlap service')), (provider.supplier_id,), (),
        )
        shared = self.store.create_plan('water', 'Overlapping plan', provider.supplier_id)
        # This is the persisted association written for migrated preset plans.
        with self.conn:
            self.conn.execute(
                "UPDATE utility_plan_metadata SET catalog_service_id=?, origin='explicit' WHERE plan_id=?",
                (service.catalog_service_id, shared.plan_id),
            )
        self.click(app.btn_catalogue)
        card = next(w for w in descendants(providers) if hasattr(w, 'get_title')
                    and w.get_title() == provider.name)
        first = self.open_catalogue_editor(catalogue, card, 'Редагувати назву')
        stale = self.open_catalogue_editor(catalogue, card, 'Редагувати назву')
        self.assertEqual(provider.name, first.text('name'))
        self.fill(first.entries['name'], '  ')
        self.click(first.save)
        self.assertIn('Вкажіть назву', first.error.get_text())
        self.assertEqual('  ', first.text('name'))
        self.assertNotIn('Спільні тарифні плани', {w.get_label() for w in descendants(tariff_page)
                                                  if isinstance(w, Gtk.Button)})
        self.choose(self.shell_selector(app), self.a)
        self.submit(first, name='Newer provider')
        self.fill(stale.entries['name'], '  Retained input  ')
        self.click(stale.save)
        self.assertIn('відкрийте форму знову', stale.error.get_text())
        self.assertEqual('  Retained input  ', stale.text('name'))
        stale.window.destroy()
        self.assertIn(replace(provider, name='Newer provider'), self.workflow.list_suppliers())

        self.click(app.btn_catalogue)
        catalogue.widget.set_current_page(2)
        self.assertIn('Newer provider · Overlap service', self.rendered(tariff_page))
        self.assertEqual(1, self.rendered(tariff_page).count(shared.name))
        shared_page = self.open_shared_plans(app)
        self.assertNotIn(shared.name, self.rendered(shared_page.widget))
        self.click(self.catalogue_button(tariff_page, 'Назад до тарифів'))
        self.click(self.catalogue_button(tariff_page, 'Відкрити тариф'))
        overlap = self.open_catalogue_editor(catalogue, tariff_page, 'Редагувати / копіювати')
        self.assertEqual(shared.name + ' (копія)', overlap.text('name'))
        self.fill(overlap.entries['effective_date'], '2026-03-01')
        self.fill(overlap.entries['supply'], '8')
        self.click(self.catalogue_button(overlap.window, 'Попередній перегляд'))
        before = self.native_facts()
        self.choose(self.shell_selector(app), GtkHouseholdShell.MANAGEMENT)
        self.click(self.catalogue_button(overlap.window, 'Лише зберегти ставки'))
        self.assertTrue(overlap.error.get_visible())
        self.assertEqual(before, self.native_facts())
        overlap.window.destroy()
        self.click(app.btn_catalogue)
        self.assertFalse(any(isinstance(w, Gtk.Button) and w.get_label() == 'Редагувати / копіювати'
                             for w in descendants(tariff_page)))
        catalogue.widget.set_current_page(1)
        create = self.open_catalogue_editor(catalogue, providers, 'Додати постачальника')
        self.submit(create, name='Management provider')
        self.assertIn('Management provider', self.rendered(providers))

    def test_reactive_supplier_tariff_draft(self):
        from core.utility_configuration import ProviderOffering, ServiceType
        self.store.create_service_type(ServiceType('tariff-type', 'Tariff type', 'volume'))
        provider = self.store.create_supplier('Tariff provider')
        self.store.create_provider_offering(ProviderOffering('tariff-offer', provider.supplier_id, 'tariff-type'))
        app = self.build_test_shell()
        self.click(app.btn_catalogue)
        app.catalogue.widget.set_current_page(1)
        page = app.catalogue.pages['providers']
        editor = self.open_catalogue_editor(app.catalogue, page, 'Новий тариф постачальника')
        self.choose(editor.choices['offering'], 'tariff-offer')
        prepare = self.find_button(editor.window, 'Перевірити тариф')
        count = editor.component_count
        self.assertEqual(5, count.get_adjustment().get_upper())
        count.spin(Gtk.SpinType.STEP_FORWARD, 1)
        self.assertEqual(2, count.get_value_as_int())
        count.set_text('5')
        count.update()
        self.assertEqual(5, count.get_value_as_int())
        count.set_value(10)
        self.assertEqual(5, count.get_value_as_int())
        controllers = count.observe_controllers()
        scroll_guard = next(controllers.get_item(i) for i in range(controllers.get_n_items())
                            if isinstance(controllers.get_item(i), Gtk.EventControllerScroll)
                            and controllers.get_item(i).get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)
        self.assertTrue(scroll_guard.emit('scroll', 0.0, -1.0))
        self.assertEqual(5, count.get_value_as_int())
        count.set_value(1)
        def visible(widget):
            from ui.form_style import FormSection
            return widget.get_ancestor(FormSection).get_visible()
        def enabled():
            return editor.save.get_sensitive()
        def error():
            return editor.error.get_text()
        set_count = count.set_value
        def get_text(entry):
            return entry.get_text()
        _, title, kind, unit, role, rate = editor.components[0]
        self.assertFalse(visible(unit))
        self.assertFalse(visible(role))
        self.fill(unit, 'stale unit')
        self.fill(role, 'stale role')
        self.choose(kind, 'quantity')
        self.assertTrue(visible(unit))
        self.assertFalse(visible(role))
        self.choose(kind, 'metered')
        self.assertTrue(visible(unit))
        self.assertTrue(visible(role))
        self.choose(kind, 'fixed')
        set_count(3)
        self.fill(title, 'Fixed')
        self.fill(editor.components[1][1], 'Quantity')
        discarded = editor.components[2][1]
        set_count(2)
        self.assertEqual(2, len(editor.components))
        self.assertIs(title, editor.components[0][1])
        self.assertIsNot(discarded, editor.components[1][1])
        self.assertEqual('Quantity', get_text(editor.components[1][1]))
        self.fill(editor.entries['name'], '')
        self.click(prepare)
        self.assertIn('назву тарифу', error())
        self.fill(editor.entries['name'], 'Reactive tariff')
        self.fill(editor.entries['date'], 'invalid')
        self.click(prepare)
        self.assertIn('дату', error())
        self.assertEqual('invalid', get_text(editor.entries['date']))
        self.fill(editor.entries['date'], '2026-02-01')
        _, title2, kind2, unit2, role2, rate2 = editor.components[1]
        self.choose(kind2, 'quantity')
        self.click(prepare)
        self.assertIn('одиницю', error())
        self.fill(unit2, 'м³')
        self.choose(kind2, 'metered')
        self.click(prepare)
        self.assertIn('регістра', error())
        self.fill(role2, 'Лічильник')
        for invalid in ('wrong', '-1', 'NaN', 'Infinity'):
            self.fill(rate2, invalid)
            self.click(prepare)
            self.assertIn('ставку', error())
            self.assertEqual(invalid, get_text(rate2))
        self.fill(rate2, '')
        self.click(prepare)
        self.assertTrue(enabled())
        self.click(prepare)
        self.assertTrue(enabled())
        self.fill(rate, '12.5')
        self.assertFalse(enabled())
        self.click(prepare)
        before = self.native_facts()
        with patch.object(self.workflow, 'submit_catalogue', side_effect=ValueError('Catalogue preparation changed')):
            self.click(editor.save)
        self.assertIn('змінилися', error())
        self.assertFalse(enabled())
        self.assertEqual(before, self.native_facts())
        self.assertEqual('12.5', get_text(rate))
        self.click(prepare)
        self.click(editor.save)
        plan = next(p for p in self.workflow.list_utility_plans() if p.name == 'Reactive tariff')
        self.assertEqual(2, len(plan.components))
        self.assertEqual(('', None), (plan.components[0].unit, plan.components[0].channel_key))
        self.assertEqual(('м³', '2'), (plan.components[1].unit, plan.components[1].channel_key))
        self.assertEqual(Decimal('12.5'), plan.components[0].rates[0].value)
        self.assertIsNone(plan.components[1].rates[0].value)
        self.assertEqual(('Лічильник', 'м³'), (plan.measurement_roles[0].title, plan.measurement_roles[0].unit))
        self.assertIn('Tariff type: Reactive tariff', self.rendered(page))

    def test_offering_duplicate_and_stale_forms_preserve_choices(self):
        from core.utility_configuration import ServiceType
        self.store.create_service_type(ServiceType('pair-type', 'Pair type', 'volume'))
        provider = self.store.create_supplier('Pair provider')
        other = self.store.create_supplier('Other provider')
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.click(app.btn_catalogue)
        app.catalogue.widget.set_current_page(1)
        page = app.catalogue.pages['providers']

        def open_offering():
            return self.open_catalogue_editor(app.catalogue, page, 'Додати тип послуги постачальника')

        first, second = open_offering(), open_offering()
        for editor in (first, second):
            self.choose(editor.choices['provider'], provider.supplier_id)
            self.choose(editor.choices['type'], 'pair-type')
        self.choose(first.choices['provider'], other.supplier_id)
        self.choose(first.choices['provider'], provider.supplier_id)
        before = self.native_facts()
        self.click(first.save)
        self.assertEqual(len(before['utility_provider_offerings']) + 1, len(self.native_facts()['utility_provider_offerings']))
        self.assertTrue(any(o.provider_id == provider.supplier_id and o.service_type_id == 'pair-type' for o in self.workflow.list_provider_offerings()))
        before = self.native_facts()
        self.click(second.save)
        self.assertTrue(second.error.get_text())
        self.assertEqual((provider.supplier_id, 'pair-type'), (second.key('provider'), second.key('type')))
        self.assertEqual(before, self.native_facts())
        duplicate = open_offering()
        self.choose(duplicate.choices['provider'], provider.supplier_id)
        self.choose(duplicate.choices['type'], 'pair-type')
        self.click(duplicate.save)
        self.assertTrue(duplicate.error.get_text())
        self.assertEqual((provider.supplier_id, 'pair-type'), (duplicate.key('provider'), duplicate.key('type')))
        self.assertEqual(before, self.native_facts())

        controls = [(type(w), w.get_label()) for w in descendants(duplicate.window) if isinstance(w, Gtk.Button)]
        labels = self.rendered(duplicate.window)
        self.click(duplicate.save)
        self.assertEqual(before, self.native_facts())
        self.assertEqual(controls, [(type(w), w.get_label()) for w in descendants(duplicate.window) if isinstance(w, Gtk.Button)])
        self.assertEqual(labels, self.rendered(duplicate.window))
        self.assertEqual(1, sum(caption == 'Підтвердити послугу постачальника' for _, caption in controls))
        cancelled = open_offering()
        cancelled.window.destroy()
        self.assertEqual(before, self.native_facts())
