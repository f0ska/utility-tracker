"""GTK household controls run against the actual shared workflow and adapters."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from app_gtk import UtilityTrackerApp
from application.composition import DesktopApplication, build_desktop_application
from application.desktop_interfaces import DesktopWorkflows
from application.household_storage import (
    CatalogServiceCommand,
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.metering import MeasurementChannel
from core.utility_configuration import (
    CatalogService,
    MeasurementBinding,
    MeterCapability,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from tests.parity import household_cases
from ui.households import (
    GtkHouseholdAccounts,
    GtkHouseholdMeters,
    GtkHouseholdServices,
    GtkHouseholdShell,
    GtkHouseholdTariffs,
    GtkProviders,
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
        constructors = {'shell': GtkHouseholdShell, 'services': GtkHouseholdServices, 'accounts': GtkHouseholdAccounts, 'tariffs': GtkHouseholdTariffs, 'meters': GtkHouseholdMeters, 'providers': GtkProviders}
        page = constructors[kind](cast(DesktopWorkflows, self.workflow), lambda: None)
        page.refresh()
        self.pages.append(page)
        return page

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
            self.assertFalse(app.btn_providers.get_visible())
            self.assertFalse(app.btn_tariffs.get_visible())
            for control in (app.btn_hist, app.btn_accs, app.btn_meters,
                            app.btn_services, app.btn_readings):
                self.assertFalse(control.get_sensitive())
            self.assertTrue(app.dashboard_warning.get_visible())
            self.assertIn('Осель не знайдено', app.dashboard_warning.get_label())
            self.assertEqual(Gtk.Align.FILL, app.household_shell.controls['new'].get_halign())
            app.switch_tab('tariffs')
            self.assertEqual('dashboard', app.stack.get_visible_child_name())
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
            self.assertNotIn('create', app.meters.household.controls)
            self.assertNotIn('binding', app.meters.household.controls)
            self.assertEqual(first_id, self.shell_selector(app).get_selected_key())
            desktop.workflows.select_legacy()
            app._workspace_changed()
            self.assertIsNone(self.shell_selector(app).get_selected_key())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.assertEqual('Оберіть оселю, щоб продовжити.', app.dashboard_warning.get_label())
            self.choose(app.household_shell.selector, first_id)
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
            for button in (app.btn_dash, app.btn_hist, app.btn_tariffs, app.btn_accs,
                           app.btn_meters, app.btn_services, app.btn_readings):
                self.assertFalse(button.get_sensitive())
            self.assertTrue(app.btn_catalogue.get_sensitive())
            for route in ('dashboard', 'history', 'tariffs', 'accounts', 'meters', 'services', 'details'):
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
            accounts[provider] = workflow.create_account(context, name, supplier.supplier_account_id).account_id
        ids = [workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),)).stream.stream_id
               for _ in range(2)]
        members = tuple(MeterCapability(identity, 'main', 'м³') for identity in ids)
        setup = ServiceSetup(self.a, first, accounts[first], 'metered', '2026-02', 'switch-water', 'Питна вода',
                             'old', bindings=(MeasurementBinding('new', 'volume', 'water', '2026-02', members, 'SUM'),))
        service = workflow.commit_service(workflow.prepare_service(setup))
        later = ServiceChange(self.a, service.service_id, second, accounts[second], 'metered', '2026-06', 'new',
                              bindings=(MeasurementBinding(service.service_id, 'usage', 'volume', '2026-06', members, 'SUM'),))
        workflow.commit_service(workflow.prepare_service(later))
        app = self.open_services_from_shell()
        row = (service.service_id, 'switch')
        self.assertEqual('Змінити постачальника', app.services.controls[row].get_label())
        before = self.native_facts()
        cancelled = self.open(app.services, row)
        self.fill(cancelled.entries['month'], '2026-03')
        self.click(self.find_button(cancelled.box, 'Закрити'))
        self.assertEqual(before, self.native_facts())

        def prepare():
            editor = self.open(app.services, row)
            self.assertNotIn('service', editor.choices)
            self.assertIn('Вода для переходу', self.rendered(editor.box))
            self.assertIn('Питна вода', self.rendered(editor.box))
            self.fill(editor.entries['month'], '2026-06')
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
        self.click(valid.save)
        self.assertFalse(valid.window.get_visible())
        earlier = workflow.resolve_service(service.service_id, '2026-02')
        after = workflow.resolve_service(service.service_id, '2026-03')
        future = workflow.resolve_service(service.service_id, '2026-06')
        self.assertEqual(first, earlier.assignment.provider_id)
        self.assertEqual((second, accounts[second], 'new'), (
            after.assignment.provider_id, after.assignment.account_id, after.assignment.plan_id,
        ))
        self.assertEqual('2026-06', future.assignment.effective_month)
        assert after.measurement_bindings is not None
        binding, = after.measurement_bindings
        self.assertEqual(('usage', 'volume', 'SUM', set(members)),
                         (binding.component_key, binding.role_key, binding.operation, set(binding.sources)))

    def test_native_canonical_cessation_confirms_exact_cutoff_and_future_resumption(self):
        service = self.canonical_fixed_service()
        workflow = self.workflow
        workflow.submit_activity(workflow.activity_form(service.service_id, '2026-06', active=False))
        workflow.submit_resume(workflow.resume_form(service.service_id, '2026-06'), ())
        app = self.open_services_from_shell()
        row = (service.service_id, 'cease')
        self.assertEqual('Припинити послугу', app.services.controls[row].get_label())
        self.assertIn((self.services[self.a].service_id, 'disable'), app.services.controls)
        before = self.native_facts()
        cancelled = self.open(app.services, row)
        self.fill(cancelled.entries['month'], '2026-03')
        self.click(self.find_button(cancelled.box, 'Перевірити'))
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
        workflow.submit_activity(workflow.activity_form(service.service_id, '2026-08', active=False))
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

    def test_missing_database_opens_catalogue_before_first_household(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'first.sqlite'
            def build(*, database, clock):
                return build_desktop_application(database=database, clock=lambda: datetime(2026, 2, 21))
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
            service = workflows.save_catalog_service_with_providers(
                CatalogServiceCommand(CatalogService('internet', 'Інтернет')),
                (),
                ('Провайдер',),
            )
            provider, = workflows.list_suppliers()
            tariff = ServiceTariffPlan(
                'internet-tariff', provider.supplier_id, service.catalog_service_id, 'Домашній інтернет',
                (TariffComponentDefinition('monthly', 'Абонплата', ChargeKind.FIXED, '', None,
                                           (TariffRateDefinition('2026-01-01', Decimal('250')),)),),
            )
            workflows.create_service_tariff_plan(tariff)
            self.click(app.btn_catalogue)
            self.assertEqual('catalogue', app.stack.get_visible_child_name())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.assertFalse(app.btn_tariffs.get_visible())
            self.assertFalse(app.btn_providers.get_visible())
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
            self.exercise_catalogue_subscription_and_meter(app, database, provider.supplier_id)

    def exercise_catalogue_subscription_and_meter(self, app, database, provider):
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
        meters = app.meters.household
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
        self.assertFalse(editor.choices['submission'].set_selected_key(other_personal.supplier_account_id))
        self.choose(editor.choices['account'], account.account_id)
        self.choose(editor.choices['submission'], personal.supplier_account_id)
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
        self.fill(editor.entries['month'], '2026-02')
        self.click(editor.save)
        self.assertFalse(editor.window.get_visible())
        subscription, = workflows.list_services()
        resolved = workflows.resolve_service(subscription.service_id, '2026-02')
        self.assertEqual(account.account_id, resolved.assignment.account_id)
        self.assertEqual(plan.plan_id, resolved.assignment.plan_id)
        bindings = resolved.measurement_bindings
        assert bindings is not None
        self.assertEqual((identities[1], '1'), (bindings[0].sources[0].stream_id, bindings[0].sources[0].channel_id))
        self.assertEqual('services', app.stack.get_visible_child_name())
        self.assertIn('Вода', self.rendered(app.services.widget))
        self.assertEqual(2, len(workflows.list_meters()))
        self.assertTrue(all(not meter.snapshot.episodes for meter in workflows.list_meters()))

        monthly = open_editor(app.services, 'new')
        self.choose(monthly.choices['service'], 'internet')
        self.assertFalse(monthly.choices['provider'].set_selected_key(alternate))
        self.choose(monthly.choices['provider'], provider)
        self.choose(monthly.choices['method'], 'monthly_amount')
        self.assertIsNone(monthly.choices['plan'].get_selected_key())
        self.fill(monthly.entries['month'], '2026-02')
        self.click(monthly.save)
        internet = next(service for service in workflows.list_services() if service.catalog_service_id == 'internet')
        self.assertIsNone(workflows.resolve_service(internet.service_id, '2026-02').assignment.plan_id)
        self.assertIn('Інтернет', self.rendered(app.services.widget))

        self.click(app.btn_meters)
        meters = app.meters.household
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
        self.choose(retained.choices['service'], 'internet')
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
            GtkBalanceAdjustmentCancellationForm,
            GtkBalanceAdjustmentForm,
            GtkPaymentCancellationForm,
        )
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        service, account = self.services[self.a].service_id, self.accounts[self.a].account_id
        forms = []
        def capture(constructor):
            def create(*args):
                form = constructor(*args)
                forms.append(form)
                return form
            return create
        with ExitStack() as stack:
            for constructor in (GtkBilledForm, GtkPaymentForm, GtkBalanceAdjustmentCancellationForm, GtkBalanceAdjustmentForm, GtkPaymentCancellationForm):
                stack.enter_context(patch('app_gtk.' + constructor.__name__, side_effect=capture(constructor)))
            errors = stack.enter_context(patch.object(app, 'show_error_dialog'))
            stack.enter_context(patch.object(app, 'show_info_dialog'))
            def open_form(kind):
                if kind == 'payment':
                    app.on_pay_clicked('2026-01', service)
                elif kind == 'billed':
                    app.on_enter_billed_clicked('2026-01', service)
                elif kind == 'payment_cancel':
                    app.on_cancel_payment_clicked('2026-01', service)
                elif kind == 'adjustment':
                    app.open_balance_adjustment(account)
                else:
                    app.open_balance_adjustment(account)
                    self.click(self.find_button(forms[-1].widget, 'Скасувати'))
                form = forms[-1]
                captions = {'payment': 'Підтвердити оплату', 'billed': 'Зберегти', 'payment_cancel': 'Скасувати оплату', 'adjustment': 'Зберегти коригування', 'adjustment_cancel': 'Скасувати коригування'}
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
                if kind == 'adjustment':
                    result['selected'] = form._credit.get_active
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
        buttons = [self.find_button(app.dashboard.widget, 'Детально'), self.find_button(app.dashboard.widget, 'Швидкий звіт'), self.find_button(app.history.widget, 'Детально'), self.find_button(app.history.widget, 'Експорт')]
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
            for transition in ('b', 'a', 'legacy-roundtrip'):
                if transition == 'legacy-roundtrip':
                    self.workflow.select_legacy()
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
            opened.assert_called_once_with('2026-06')
            self.assertIn('12.00', self.rendered(app.details.widget))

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
        self.choose(app.household_shell.selector, '')
        self.click(app.btn_meters)
        context = self.workflow.context
        metering_page = app.meters
        selector_items = tuple(self.shell_selector(app)._keys)
        app.meters.address.set_text('Synthetic')
        self.click(app.meters.create_household)
        self.assertTrue(app.meters.error.get_visible())
        self.assertTrue(app.meters.error.has_css_class('form-error'))
        self.assertEqual('Synthetic', app.meters.address.get_text())
        self.assertEqual(selector_items, tuple(self.shell_selector(app)._keys))
        app.meters.name.set_text('C')
        app.meters.address.set_text('Synthetic')
        self.click(app.meters.create_household)
        created = next(h for h in self.workflow.list_households() if h.name == 'C')
        current_context = self.workflow.context
        assert current_context is not None
        self.assertEqual('legacy', current_context.workspace_kind)
        self.assertEqual(context, self.workflow.context)
        self.assertIs(metering_page, app.meters)
        self.assertEqual('meters', app.stack.get_visible_child_name())
        self.assertTrue(app.btn_meters.has_css_class('sidebar-button-active'))
        self.assertIn(created.household_id, self.shell_selector(app)._keys)
        self.assertEqual('', self.shell_selector(app).get_selected_key())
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
        self.choose(app.household_shell.selector, '')
        current_context = self.workflow.context
        assert current_context is not None
        self.assertEqual('legacy', current_context.workspace_kind)

    def test_empty_month_shell_save_and_stale_dialog(self):
        from ui.period_form import GtkPeriodForm
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.choose(app.household_shell.selector, '')
        self.click(app.btn_meters)
        app.meters.name.set_text('Empty')
        self.click(app.meters.create_household)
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

    def test_shell_legacy_roundtrip_fresh_and_stale_creation(self):
        self.conn.execute("INSERT INTO utility_services(key,title,billing_mode,account_key,sort_order) VALUES ('water','Water','calculated','water',0)")
        self.conn.execute("INSERT INTO meter_channels(service_key,key,title,unit,sort_order) VALUES ('water','main','Main','m3',0)")
        self.conn.execute("INSERT INTO tariff_components(service_key,key,title,charge_kind,channel_id,sort_order) VALUES ('water','supply','Supply','metered',1,0)")
        self.conn.commit()
        self.workflow.select_legacy()
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.refresh_meters()
        old = app.meters
        self.choose(app.household_shell.selector, self.a)
        self.choose(app.household_shell.selector, '')
        self.exercise_fresh_and_stale_legacy_creation(old, app.meters, lambda page, key: self.choose(page.households, key))
        retained = self.retain_legacy_meter_editors(app.meters)
        self.choose(app.household_shell.selector, self.a)
        self.choose(app.household_shell.selector, '')
        self.assert_stale_meter_editors(retained)
        for editor in retained:
            editor.window.destroy()

    def test_sidebar_bundled_symbolic_route_images(self):
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.win.present()
        self.drain()
        buttons = dict(zip(('dashboard','history','tariffs','accounts','meters','services'),
                           (app.btn_dash,app.btn_hist,app.btn_tariffs,app.btn_accs,app.btn_meters,app.btn_services)))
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
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        for key in ('accounts', 'tariffs', 'meters', 'services', 'history', 'dashboard'):
            self.click(getattr(app, {'accounts': 'btn_accs', 'tariffs': 'btn_tariffs', 'meters': 'btn_meters', 'services': 'btn_services', 'history': 'btn_hist', 'dashboard': 'btn_dash'}[key]))
            self.assertEqual(key, app.stack.get_visible_child_name())
        self.assertIn('Water', self.rendered(app.dashboard.widget))
        self.assertIn('Потрібні показники', self.rendered(app.dashboard.widget))
        self.assertIn('a', self.rendered(app.dashboard.widget))
        self.assertIn('0.00 грн', self.rendered(app.history.widget))
        app.show_details_view('2026-01')
        self.assertIn('123.00', self.rendered(app.details.widget))
        from ui.period_form import GtkPeriodForm
        locked = GtkPeriodForm(self.workflow.period_form('2026-01'), lambda _c: self.fail('Locked fields submitted'), lambda: None)
        self.assertFalse(locked._save.get_sensitive())
        from ui.reporting_forms import GtkExportForm, GtkQuickReport
        copied = []
        report = GtkQuickReport(self.workflow.quick_report('2026-01'), copied.append)
        copy = next(w for w in descendants(report.widget) if isinstance(w, Gtk.Button))
        self.click(copy)
        self.assertEqual(['110'], copied)
        form = self.workflow.export_form()
        exports = []
        export = GtkExportForm(form, lambda c: exports.append(self.workflow.build_export(c)), lambda: None)
        self.click(self.find_button(export.widget, form.export_label))
        self.assertEqual(1, len(exports))
        self.assertEqual(self.a, exports[0].workbook['Про експорт']['B4'].value)
        self.assertEqual(123, exports[0].workbook['Періоди']['B5'].value)
        self.assertEqual(110, exports[0].workbook['Показники']['F5'].value)
        self.choose(app.household_shell.selector, self.b)
        app.show_details_view('2026-01')
        self.assertIn('87.00', self.rendered(app.details.widget))
        self.assertNotIn('123.00', self.rendered(app.details.widget))

    def test_stale_native_legacy_creation_and_retained_dashboard_action(self):
        from application.desktop_contract import ActionKey
        self.workflow.select_legacy()
        from ui.metering import GtkMetering
        old_meter = GtkMetering(self.workflow, lambda _r: None)
        old_meter.refresh()
        old_meter.supplier_name.set_text('Stale supplier')
        self.workflow.select_household(self.a)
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
        self.workflow.select_legacy()
        self.click(old_meter.create_supplier)
        self.assertIn('змінився', old_meter.error.get_text())
        self.assertNotIn('Stale supplier', [s.name for s in self.workflow.list_suppliers()])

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

        from gi.repository import Graphene

        page = self.make_page('meters')
        window = Gtk.Window(title='Fixture page validation')
        self.addCleanup(window.destroy)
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
            self.assertEqual('Спочатку додайте послугу', page.error.get_text())
            self.assertTrue(page.error.get_visible())
            self.assertTrue(page.error.get_mapped())
            self.assertTrue(page.error.get_wrap())
            self.assertTrue(page.error.has_css_class('form-error'))
            viewport = page.widget.get_child()
            ok, point = page.error.compute_point(viewport, Graphene.Point())
            self.assertTrue(ok)
            self.assertGreaterEqual(point.y, adjustment.get_value())
            self.assertLessEqual(point.y + page.error.get_height(), adjustment.get_value() + adjustment.get_page_size())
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
        for selected in (self.a, '', self.a, empty, self.a):
            self.choose(app.household_shell.selector, selected)
            for route, command in (('accounts', app.btn_accs), ('tariffs', app.btn_tariffs)):
                self.click(command)
                adapter = getattr(app, route)
                for _ in range(2):
                    adapter.refresh()
                    if not selected:
                        continue
                    page = adapter.household
                    if route in retained_boxes:
                        self.assertIs(retained_boxes[route], page.box)
                    retained_boxes[route] = page.box
                    self.assertIsNone(page.widget.get_child())
                    self.assertIs(page.box.get_ancestor(Gtk.ScrolledWindow), adapter.widget)
                    self.assertIsNone(adapter.widget.get_parent().get_ancestor(Gtk.ScrolledWindow))
                    self.assertEqual([24] * 4, [page.box.get_margin_top(), page.box.get_margin_bottom(),
                                               page.box.get_margin_start(), page.box.get_margin_end()])
                    for width in (450, 760):
                        allocate_stack(self, app, width)
                        x, y, _, _ = bounds(page.box, app.stack)
                        self.assertEqual((24, 24), (x, y))
        for route, command, key in (('accounts', app.btn_accs, 'supplier'),
                                    ('tariffs', app.btn_tariffs, 'new'),
                                    ('meters', app.btn_meters, 'binding')):
            self.click(command)
            page = getattr(app, route).household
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
            self.choose(app.household_shell.selector, '')
            self.click(app.btn_meters)
            self.assertIs(app.meters.layout.get_ancestor(Gtk.ScrolledWindow), app.meters.widget)
            app.meters.name.set_text('')
            app.meters.address.set_text('Retained fixture address')
            self.click(app.meters.create_household)
            self.assertTrue(app.meters.error.get_visible())
            self.assertEqual('Retained fixture address', app.meters.address.get_text())
            self.assertNotIn('new', app.household_shell.controls)
            self.assertNotIn('Нова оселя', self.rendered(app.household_shell.widget))
            observe(app.win, f'legacy-meters-{size[0]}', size)
            sidebar = app.btn_dash.get_parent()
            self.assertIsNone(sidebar.get_ancestor(Gtk.ScrolledWindow))
            previous_bottom = 0
            for control in (app.btn_dash, app.btn_hist, app.btn_tariffs, app.btn_accs, app.btn_meters, app.btn_services, app.household_shell.widget, sidebar.get_last_child()):
                ok, point = control.compute_point(app.win, Graphene.Point())
                self.assertTrue(ok)
                self.assertGreaterEqual(point.y, previous_bottom)
                self.assertLessEqual(point.y + control.get_height(), app.win.get_height())
                previous_bottom = point.y + control.get_height()
            for control in (app.btn_dash, app.btn_hist, app.btn_tariffs, app.btn_accs, app.btn_meters, app.btn_services):
                icon = control.get_child().get_first_child()
                self.assertEqual(18, icon.get_pixel_size())
                self.assertTrue(icon.get_paintable().is_symbolic())
            self.assertTrue(app.btn_meters.has_css_class('sidebar-button-active'))
            self.choose(app.household_shell.selector, self.a)
            for button, route in ((app.btn_meters, 'meters'), (app.btn_services, 'services'), (app.btn_accs, 'accounts'), (app.btn_tariffs, 'tariffs')):
                self.click(button)
                self.assertEqual(route, app.stack.get_visible_child_name())
                observe(app.win, f'household-{route}-{size[0]}', size)
            self.choose(app.household_shell.selector, '')
            self.click(app.btn_services)
            self.assertIn('Оберіть оселю', self.rendered(app.stack.get_visible_child()))
        self.choose(app.household_shell.selector, self.a)
        self.click(app.btn_services)
        page = app.services
        service_id = self.services[self.a].service_id
        for key in ('new', (service_id, 'assignment'), (service_id, 'disable'), (service_id, 'resume'), (service_id, 'defaults'), (service_id, 'history')):
            editor = self.open(page, key)
            observe(editor.window, 'service-' + (key if isinstance(key, str) else key[1]))
            editor.window.destroy()
        self.click(app.btn_accs)
        page = app.accounts.household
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
        self.click(app.btn_tariffs)
        tariffs = app.tariffs.household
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
        meters = app.meters.household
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

    def test_reactive_supplier_tariff_draft(self):
        from core.utility_configuration import ProviderOffering, ServiceType
        self.store.create_service_type(ServiceType('tariff-type', 'Tariff type', 'volume'))
        provider = self.store.create_supplier('Tariff provider')
        self.store.create_provider_offering(ProviderOffering('tariff-offer', provider.supplier_id, 'tariff-type'))
        page = self.make_page('providers')
        editor = page.new_utility()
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
        self.click(app.btn_providers)
        self.pages.append(app.providers)
        first, second = app.providers.offering(), app.providers.offering()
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
        duplicate = app.providers.offering()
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
        cancelled = app.providers.offering()
        cancelled.window.destroy()
        self.assertEqual(before, self.native_facts())
