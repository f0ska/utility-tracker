"""GTK household controls run against the actual shared workflow and adapters."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from os import environ
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import gi

from tests.gtk_x11 import window_xid

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gtk

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.catalogue_storage import CatalogServiceCommand
from application.desktop.household_contract import SharedRateEdit
from application.desktop.interfaces import DesktopWorkflows
from application.household_storage import (
    MeterMetadata,
    ServiceChange,
    ServiceSetup,
)
from composition import (
    DesktopApplication,
    build_desktop_application,
    build_desktop_workflow,
)
from composition.gtk_application import UtilityTrackerApp
from composition.launch import WorkspaceLaunch
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdError, MeasurementBinding, MeterCapability
from core.metering import ChannelValue, MeasurementChannel
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ProviderOffering,
    ServiceTariffPlan,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
)
from gtk_ui.form_style import FormFeedback
from gtk_ui.households.services import GtkHouseholdServices
from gtk_ui.views import GtkEditor, GtkPage
from presentation.households.selection import MANAGEMENT_CHOICE
from tests.gtk_household_controls import (
    GtkHouseholdControls,
    catalogue_card,
    catalogue_inline_buttons,
    catalogue_menu_items,
    descendants,
)
from tests.parity import household_cases, household_screen_cases


class GtkHouseholdConformanceTests(
    GtkHouseholdControls, household_screen_cases.HouseholdScreenCases, household_cases.HouseholdCases,
):

    def catalogue_meter_service(self, identity):
        if identity not in {service.catalog_service_id for service in self.workflow.list_catalog_services()}:
            self.workflow.save_catalog_service_with_providers(
                CatalogServiceCommand(CatalogService(identity, identity)), (), (f'Постачальник {identity}',),
            )

    def make_page(self, kind):
        if kind == 'tariffs':
            return self.open_shared_plans(self.build_test_shell())
        if kind == 'services':
            page = GtkHouseholdServices(cast(DesktopWorkflows, self.workflow), lambda: None)
            page.refresh()
        else:
            page = self.make_shared_page(kind, self.workflow, GtkPage())
        self.pages.append(page)
        return page

    def build_test_shell(self):
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        return app

    # Shared screens

    def open_shell(self, workflow):
        self.workflow = workflow
        return self.build_test_shell()

    def new_view(self):
        return GtkPage()

    def dismiss(self, editor):
        editor.window._on_key_pressed(None, Gdk.KEY_Escape, 0, 0)
        self.drain()

    def error_text(self, owner):
        self.assertEqual(bool(owner.error.get_text()), owner.error.get_visible())
        return owner.error.get_text()

    def set_number(self, editor, key, value):
        editor.numbers[key].set_value(value)
        self.drain()

    def focused(self, control):
        focus = control.get_root().get_focus()
        return focus is control or focus is not None and focus.is_ancestor(control)

    def is_open(self, editor):
        return editor.window.get_visible()

    def selected_tab(self, page):
        return page.tabs.get_current_page()

    def open_shared_plans(self, app):
        self.click(app.sidebar['catalogue'])
        app.catalogue.widget.set_current_page(2)
        host = app.catalogue.pages['tariffs']
        shared, = catalogue_inline_buttons(host, 'Спільні тарифні плани')
        self.assertFalse(list(catalogue_menu_items(host, 'Спільні тарифні плани')))
        self.click(shared)
        create, = catalogue_inline_buttons(host, 'Новий план')
        self.assertTrue(create.has_css_class('btn-primary'))
        self.assertFalse(list(catalogue_menu_items(host, 'Новий план')))
        return SimpleNamespace(widget=host, catalogue=app.catalogue, dialogs=[])

    def open(self, page, key):
        if isinstance(page, GtkHouseholdServices) and isinstance(key, tuple) and key not in page.controls:
            if (key[0], 'open') not in page.controls:
                self.click(page.controls['back'])
            self.click(page.controls[key[0], 'open'])
        if not hasattr(page, 'catalogue'):
            return super().open(page, key)
        if key == 'new':
            root, caption = page.widget, 'Новий план'
        else:
            plan = next(item for item in self.workflow.list_plans() if item.plan_id == key)
            root = catalogue_card(page.widget, plan.name)
            caption = 'Редагувати / копіювати'
        editor = self.open_catalogue_editor(getattr(page, 'catalogue'), root, caption)
        page.dialogs.append(editor)
        return editor

    def test_retained_configuration_and_meter_forms_reject_selection_change(self):
        self.catalogue_meter_service('electricity')
        service = self.services[self.a]
        page = self.make_page('services')
        binding = self.open(page, (service.service_id, 'binding'))
        self.submit(binding, month='2026-02')
        meters = self.make_page('meters')
        addition = self.open(meters, 'named')
        self.workflow.select_household(self.b)
        for editor in (binding, addition):
            self.click(editor.save)
            self.assertTrue(editor.error.get_visible())
            self.assertTrue(editor.window.get_visible())

    def test_unnamed_meter_keeps_its_display_name_after_serial_edit(self):
        context = self.workspace(self.workflow)
        meters = self.make_page('meters')
        meter, = self.workflow.meter_installations(context)
        editor = self.open(meters, (meter.installation_id, 'edit'))
        self.assertEqual('Лічильник', editor.text('name'))
        self.submit(editor, serial='A12')
        updated, = self.workflow.meter_installations(context)
        self.assertEqual(('Лічильник', 'A12'), (updated.metadata.name, updated.metadata.serial_number))

    def test_manual_binding_with_no_selectable_meter_disables_save(self):
        self.now = datetime(2026, 3, 21)
        old, = self.meters.meter_installations(self.a)
        self.meters.remove_meter_installation(self.a, old, '2026-02', (Decimal(115),), None)
        service = self.services[self.a]
        empty = self.open(self.make_page('services'), (service.service_id, 'binding'))
        self.submit(empty, month='2026-03')
        self.assertIn('Немає сумісних лічильників.', self.rendered(empty.window))
        self.assertFalse(self.find_button(empty.window, 'Зберегти прив’язки').get_sensitive())
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, empty.window, 'manual-binding-no-meter')
        empty.window.destroy()

    def test_meter_labels_hide_opaque_ids_and_keep_binding_and_action_keys(self):
        context = self.workspace(self.workflow)
        for name, unit, opening in (('Водомір', 'м³', '7'), ('Водомір', 'м³', '8'), ('Газомір', 'kWh', '0')):
            meter = self.workflow.create_stream(context, (MeasurementChannel('main', 'main', unit),))
            stream = meter.stream.stream_id
            self.meters.meters.install(stream, f'installed-{stream}', '2026-02', self.values(opening),
                                      expected_revision=meter.revision)
            self.conn.execute("UPDATE utility_meter_metadata SET name=?, origin='explicit' WHERE stream_id=?",
                              (name, stream))
            self.conn.commit()
            if opening == '7':
                self.add_service(self.a, stream, 'Спільний споживач')
        service = self.services[self.a]
        before = self.workflow.resolve_service(service.service_id, '2026-02').assignment
        page = self.make_page('services')
        editor = self.open(page, (service.service_id, 'binding'))
        self.submit(editor, month='2026-02')
        self.assertIn('Водопостачання', self.rendered(editor.box))
        self.assertNotIn('Газомір', self.rendered(editor.box))
        self.assertIn('Водомір №1', self.rendered(editor.box))
        self.assertIn('Водомір №2', self.rendered(editor.box))
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, editor.window, 'manual-preset-meter-group')
        for option in (widget for widget in descendants(editor.box) if isinstance(widget, Gtk.CheckButton)):
            caption = option.get_prev_sibling()
            option.set_active(isinstance(caption, Gtk.Label) and 'Водомір №2' in caption.get_text())
        self.submit(editor)
        resolved = self.workflow.resolve_service(service.service_id, '2026-02')
        self.assertEqual(before, resolved.assignment)
        bindings = resolved.measurement_bindings
        assert bindings is not None
        selected = {source.stream_id for binding in bindings for source in binding.sources}
        water = [item for item in self.workflow.meter_installations(context) if item.metadata.name == 'Водомір']
        self.assertEqual({water[1].snapshot.stream.stream_id}, selected)

        def meter_options(dialog):
            return [(option.get_prev_sibling().get_text(), option)
                    for option in descendants(dialog.box)
                    if isinstance(option, Gtk.CheckButton)]

        self.now = datetime(2026, 3, 21)
        march = self.open(page, (service.service_id, 'binding'))
        self.submit(march, month='2026-03')
        for caption, option in meter_options(march):
            option.set_active('Водомір №1' in caption)
        self.submit(march)

        editor = self.open(page, (service.service_id, 'binding'))
        self.submit(editor, month='2026-02')
        self.assertTrue(all('Водомір №2' in caption
                            for caption, option in meter_options(editor) if option.get_active()))
        self.fill(editor.entries['month'], '2026-03')
        self.click(self.find_button(editor.box, 'Завантажити місяць'))
        active = [caption for caption, option in meter_options(editor) if option.get_active()]
        self.assertTrue(active)
        self.assertTrue(all('Водомір №1' in caption for caption in active), active)
        self.submit(editor)
        for month, meter in zip(('2026-02', '2026-03'), reversed(water), strict=True):
            resolved = self.workflow.resolve_service(service.service_id, month)
            self.assertEqual({meter.snapshot.stream.stream_id}, {
                source.stream_id for binding in resolved.measurement_bindings or ()
                for source in binding.sources
            })

    def test_meter_zones_can_exceed_tariff_component_count(self):
        self.catalogue_meter_service('electricity')
        context = self.workspace(self.workflow)
        editor = self.open(self.make_page('meters'), 'named')
        spin, = (widget for widget in descendants(editor.box) if isinstance(widget, Gtk.SpinButton))
        spin.set_value(6)
        names = tuple(f'Зона {index + 1}' for index in range(6))
        for index in range(len(names)):
            self.fill(editor.entries['value', index], str(index))
        self.submit(editor, name='Шість зон', month='2026-02')
        meter = next(item for item in self.workflow.meter_installations(context)
                     if item.metadata.name == 'Шість зон')
        self.assertEqual(tuple(str(index) for index in range(1, 7)),
                         tuple(channel.role for channel in meter.snapshot.stream.channels))
        self.assertEqual(6, len(meter.history[0].values))

    def test_custom_meter_addition_and_catalogue_binding(self):
        workflow = self.workflow
        context = self.workspace(workflow)
        provider = workflow.create_provider('Теплопостачальник').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('heat', 'Тепло')), (provider,), (),
        )
        workflow.create_service_tariff_plan(ServiceTariffPlan(
            'heat-plan', provider, 'heat', 'Тепловий тариф',
            (TariffComponentDefinition('heat', 'Тепло', ChargeKind.METERED, 'Гкал', '1:1',
                                       (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
            (TariffMeasurementRole('1:1', 'Тепло', 'Гкал'),),
        ))
        personal = workflow.create_supplier_account(context, provider, 'heat')
        workflow.create_account(context, 'Тепло', personal.supplier_account_id)
        add = self.open(self.make_page('meters'), 'named')
        self.choose(add.choices['service'], 'heat')
        self.fill(add.entries['value', 0], '10')
        self.submit(add, name='Теплолічильник', month='2026-02')
        meter = next(item for item in workflow.meter_installations(context)
                     if item.metadata.name == 'Теплолічильник')
        editor = self.open(self.make_page('services'), 'new')
        self.fill(editor.entries['month'], '2026-02')
        self.choose(editor.choices['service'], 'heat')
        self.choose(editor.choices['method'], 'metered')
        self.choose(editor.choices['plan'], 'heat-plan')
        self.choose(editor.choices['source', '1'], (meter.installation_id,))
        self.submit(editor)
        self.assertEqual('', editor.error.get_text())
        service = next(service for service in workflow.list_services() if service.catalog_service_id == 'heat')
        bindings = workflow.resolve_service(service.service_id, '2026-02').measurement_bindings or ()
        self.assertEqual(((MeterCapability(meter.snapshot.stream.stream_id, '1', '—'),),),
                         tuple(binding.sources for binding in bindings))

    def test_manage_households_from_zero_through_archived_only_to_zero(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'initialized.sqlite'
            SQLiteCatalogueInitialConfiguration(database).complete()
            desktop = build_desktop_application(database=database)
            app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
            app.win = Gtk.Window()
            self.addCleanup(app.win.destroy)
            app.build_ui()
            page = app.household_management.view

            self.assertIsNone(app.household_selector.view.selector)
            self.assertTrue(app.sidebar['dashboard'].get_sensitive())
            self.assertTrue(app.sidebar['catalogue'].get_sensitive())
            self.assert_single_catalogue_route(app)
            for control in (app.sidebar['history'], app.sidebar['meters'],
                            app.sidebar['services'], app.btn_readings):
                self.assertFalse(control.get_sensitive())
            self.assertIn('Створіть першу оселю', self.rendered(app.dashboard.widget))
            self.assertEqual(Gtk.Align.FILL, app.household_selector.view.command.get_halign())
            with patch.object(desktop.workflows, 'period_form') as period_form:
                app.show_readings_entry_dialog()
                period_form.assert_not_called()
            self.click(app.household_selector.view.command)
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
            self.assertNotIn('catalogue', app.services.controls)
            self.click(app.services.controls['accounts'])
            self.assertIn('Рахунків ще немає', self.rendered(app.services.widget))
            self.assertIn('account', app.services.controls)
            app.switch_tab('meters')
            self.assertNotIn('create', app.meters.view.controls)
            self.assertNotIn('binding', app.meters.view.controls)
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

            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
            self.pages.append(page)
            self.assertEqual('household-management', app.stack.get_visible_child_name())
            self.assertNotEqual(old_context, desktop.workflows.context)
            self.assertEqual(first_id, self.workspace(desktop.workflows).household_id)
            for button in (app.sidebar['dashboard'], app.sidebar['history'],
                           app.sidebar['meters'], app.sidebar['services'], app.btn_readings):
                self.assertFalse(button.get_sensitive())
            self.assertTrue(app.sidebar['catalogue'].get_sensitive())
            for route in ('dashboard', 'history', 'service-account', 'meters', 'services', 'details'):
                app.switch_tab(route)
                self.assertEqual('household-management', app.stack.get_visible_child_name())
            with patch.object(app, 'show_error_dialog'):
                self.assertFalse(app._validate_retained_context(prior_form.context))
            self.click(app.sidebar['catalogue'])
            self.assertEqual('catalogue', app.stack.get_visible_child_name())
            selected_item = self.shell_selector(app).get_selected_item()
            self.assertIsNotNone(selected_item)
            self.assertEqual('Оберіть оселю', selected_item.get_string())
            self.assertFalse(app.sidebar['services'].get_sensitive())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
            self.assertEqual('household-management', app.stack.get_visible_child_name())

            self.click(app.sidebar['getting-started'])
            self.assertIn('Оберіть оселю', self.rendered(app.guide.widget))
            self.assertFalse(app.btn_readings.get_sensitive())
            self.assertEqual('Оберіть оселю', self.shell_selector(app).get_selected_item().get_string())
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
            self.click(app.sidebar['settings'])
            self.assertEqual('settings', app.stack.get_visible_child_name())
            self.assertEqual('Оберіть оселю', self.shell_selector(app).get_selected_item().get_string())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
            self.assertEqual('household-management', app.stack.get_visible_child_name())

            second = self.open(page, 'new')
            second.entries['name'].set_text('Однакова назва')
            self.click(second.save)
            second_id, = [row.household_id for row in desktop.workflows.list_households() if row.household_id != first_id]
            self.assertEqual(first_id, self.workspace(desktop.workflows).household_id)
            self.choose(app.household_selector.view.selector, second_id)
            self.assertTrue(app.btn_readings.get_sensitive())
            self.assertEqual(second_id, self.workspace(desktop.workflows).household_id)
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)

            for household_id in (first_id, second_id):
                self.click(self.open(page, (household_id, 'archive')).save)
            self.assertEqual((), desktop.workflows.list_households())
            self.assertIsNotNone(app.household_selector.view.selector)
            self.assertEqual(MANAGEMENT_CHOICE, self.shell_selector(app).get_selected_key())
            self.assertIsNone(self.workspace(desktop.workflows).household_id)
            self.assertEqual('household-management', app.stack.get_visible_child_name())
            self.assertTrue(app.sidebar['dashboard'].get_sensitive())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.click(app.sidebar['dashboard'])
            self.assertIn('Створіть першу оселю', self.rendered(app.dashboard.widget))
            self.assertEqual('dashboard', app.stack.get_visible_child_name())
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
            self.click(page.controls[(first_id, 'restore')])
            self.choose(app.household_selector.view.selector, first_id)
            self.assertTrue(app.sidebar['history'].get_sensitive())
            self.assertFalse(self.shell_selector(app).set_selected_key(''))
            self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)

            cancelled = self.open(page, (first_id, 'delete'))
            cancelled.window.destroy()
            self.assertEqual(2, len(desktop.workflows.list_household_management()))
            for household_id in (second_id, first_id):
                self.click(self.open(page, (household_id, 'delete')).save)
            self.assertEqual((), desktop.workflows.list_household_management())
            self.assertIsNone(app.household_selector.view.selector)
            self.assertEqual('Додати оселю', app.household_selector.view.command.get_label())
            self.click(app.sidebar['dashboard'])
            self.assertIn('Створіть першу оселю', self.rendered(app.dashboard.widget))
            self.assertFalse(app.btn_readings.get_sensitive())

    def open_services_from_shell(self):
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.click(app.sidebar['services'])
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
        self.click(app.sidebar['catalogue'])
        app.catalogue.widget.set_current_page(1)
        self.click(self.catalogue_button(app.catalogue.pages['providers'], 'Припинити пропозицію «Canonical service»'))
        dialog = next(w for w in getattr(Gtk.Window, 'list_toplevels')() if w.get_title() == 'Припинити пропозицію')
        self.addCleanup(dialog.destroy)
        caption = next(w for w in descendants(dialog) if isinstance(w, Gtk.Label)
                       and w.get_text() == 'Перший місяць без послуги (РРРР-ММ)')
        self.fill(caption.get_mnemonic_widget(), '2026-03')
        self.click(self.find_button(dialog, 'Перевірити'))
        self.assertIn('Оселя без збережених періодів · Canonical service · з 2026-03', self.rendered(dialog))
        self.click(self.find_button(dialog, 'Підтвердити припинення'))
        self.click(app.sidebar['dashboard'])
        dashboard = app.dashboard.widget
        self.assertIn('Початок роботи', self.rendered(dashboard))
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

        self.click(app.sidebar['services'])
        setup_editor = self.open(app.services, 'new')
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

        self.click(app.sidebar['dashboard'])
        retained_switch = self.find_button(dashboard, 'Змінити постачальника')
        notice_day = self.now
        self.now = datetime(2026, 5, 21)
        month = workflow.period_form('2026-04')
        workflow.submit_period(month.submission({}))
        self.now = notice_day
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
        cease.window.close()
        self.assertFalse(cease.window.get_visible())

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
        directory = self.enterContext(TemporaryDirectory())
        database = Path(directory) / 'archive.sqlite'
        now = [datetime(2026, 2, 21)]
        desktop = build_desktop_application(database=database, clock=lambda: now[0])
        workflow = desktop.workflows
        home = workflow.create_household(self.workspace(workflow), 'Оселя з кінцевим показником', None)
        other = workflow.create_household(self.workspace(workflow), 'Інша оселя', None)
        context = workflow.select_household(home.household_id)
        provider = workflow.create_provider('Постачальник').supplier_id
        other_provider = workflow.create_provider('Другий постачальник').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (provider, other_provider), (),
        )
        stream = workflow.add_meter_installation(
            context, '2026-01', 'water', 1, MeterMetadata('Водомір', '', (), None), (Decimal(100),),
        ).snapshot.stream.stream_id

        def service(key, title, supplier):
            personal = workflow.create_supplier_account(context, supplier, key)
            account = workflow.create_account(context, 'Оплата', personal.supplier_account_id)
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                key, supplier, 'water', title,
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', '1:1',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('1:1', 'Обсяг', 'м³'),),
            ))
            binding = MeasurementBinding('new', 'volume', '1:1', '2026-01', (MeterCapability(stream, '1', '—'),))
            return workflow.commit_service(workflow.prepare_service(ServiceSetup(
                home.household_id, supplier, account.account_id, 'metered', '2026-01', 'water',
                title=title, plan_id=key, bindings=(binding,),
            )))

        affected = service('water', 'Вода', provider)
        shared = service('shared', 'Спільний облік', other_provider)
        january = workflow.period_form('2026-01')
        workflow.submit_period(january.submission({field.key: '110' for group in january.groups for field in group.fields}))
        cutoff = ProviderCutoff(provider, 'water', '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))

        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop, database=database))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.refresh_meters()
        self.assertNotIn('final-readings', app.meters.view.controls)
        page = app.household_management.view
        app.services.refresh()
        self.pages.append(app.services)
        self.choose(self.shell_selector(app), MANAGEMENT_CHOICE)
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
        self.assertEqual('2026-01-31', cease.text('closure_date'))
        self.click(self.command(cease, 'Перевірити'))
        self.assertIn('Вода', self.rendered(cease.box))
        self.assertIn('Спільний облік', self.rendered(cease.box))
        cease.window.close()
        workflow.submit_activity(workflow.activity_form(affected.service_id, '2026-02', active=False))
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
            self.choose(self.shell_selector(app), MANAGEMENT_CHOICE)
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
        self.click(self.find_button(editor.box, 'Відкрити показники за 2026-02'))
        self.assertEqual(home.household_id, self.workspace(workflow).household_id)
        self.assertEqual(home.household_id, self.shell_selector(app).get_selected_key())
        form = app.meters.view.dialogs[-1]
        self.assertEqual('2026-02-28', form.text('closure_date'))
        self.click(self.command(form, 'Перевірити'))
        self.assertEqual('', form.error.get_text())
        self.assertEqual(before, persisted())
        endpoint, = (entry for key, entry in form.entries.items() if key != 'closure_date')
        self.fill(endpoint, '120')
        self.click(form.save)
        archive, charges, _ = persisted()
        self.assertEqual((), archive)
        self.assertEqual([shared.service_id], [key for _, month, key in charges if month == '2026-02'])
        self.assertEqual((ChannelValue('1', Decimal(120)),), workflow.list_streams()[0].episodes[0].closing_values)
        self.choose(self.shell_selector(app), MANAGEMENT_CHOICE)
        self.click(self.open(page, (home.household_id, 'archive')).save)
        archive, final_charges, _ = persisted()
        self.assertEqual(((home.household_id,),), archive)
        self.assertEqual(charges, final_charges)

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
            editor = self.open(page, 'new')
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
        self._native_provider_switch_retains_sum('water:1', 'volume:1')

    def test_native_dated_provider_switch_uses_one_handoff_and_two_accounts(self):
        from tests.gtk_surface_routes_conformance import capture_modal_widths

        workflow = self.workflow
        context = self.workspace(workflow)
        self.now = datetime(2026, 2, 15)
        old = workflow.create_provider('Старий постачальник').supplier_id
        new = workflow.create_provider('Новий постачальник').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('dated-water', 'Облік води')), (old, new), (),
        )
        accounts = {}
        for provider, key in ((old, 'old'), (new, 'new')):
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                key, provider, 'dated-water', key,
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', '1:1',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('1:1', 'Обсяг', 'м³'),),
            ))
            personal = workflow.create_supplier_account(context, provider, key)
            accounts[provider] = workflow.create_account(context, key, personal.supplier_account_id).account_id
        meters = self.make_page('meters')
        install = self.open(meters, 'named')
        self.choose(install.choices['service'], 'dated-water')
        self.fill(install.entries['value', 0], '100')
        self.submit(install, name='Водомір передачі', month='2026-02')
        meter = next(item for item in workflow.meter_installations(context) if item.metadata.name == 'Водомір передачі')
        stream = meter.snapshot.stream.stream_id

        def connect(title: str) -> str:
            command = ServiceSetup(
                self.a, old, accounts[old], 'metered', '2026-02', 'dated-water', title, 'old',
                bindings=(MeasurementBinding('new', 'volume', '1:1', '2026-02',
                                             (MeterCapability(stream, '1', 'м³'),)),),
            )
            return workflow.commit_service(workflow.prepare_service(command)).service_id

        retiring = connect('Питна вода')
        shared = connect('Спільний споживач')
        app = self.open_services_from_shell()
        page = app.services
        self.click(page.controls[retiring, 'open'])

        def preview(service_id: str, provider: str, plan: str = 'new',
                    day: str = '2026-02-15') -> tuple[GtkEditor, GtkEditor]:
            draft = self.open(page, (service_id, 'switch'))
            self.fill(draft.entries['month'], day[:7])
            self.choose(draft.choices['provider'], provider)
            self.choose(draft.choices['account'], accounts[provider])
            self.choose(draft.choices['plan'], plan)
            self.choose(draft.choices['source', '1'], (meter.installation_id,))
            self.fill(draft.entries['switch_date'], day)
            if environ.get('GTK_FORM_RENDER_DIR') and service_id == retiring:
                capture_modal_widths(self, draft.window, 'dated-provider-switch')
            self.click(draft.save)
            confirmation = page.dialogs[-1]
            self.assertIsNot(draft, confirmation, draft.error.get_text())
            return draft, confirmation

        draft, confirmation = preview(retiring, new)
        self.assertIn('До 2026-02-14 включно · old · Старий постачальник', self.rendered(confirmation.window))
        self.assertIn('З 2026-02-15 · new · Новий постачальник', self.rendered(confirmation.window))
        endpoint, = confirmation.entries.values()
        self.fill(endpoint, 'помилка')
        self.click(confirmation.save)
        self.assertIn('числові показники', confirmation.error.get_text())
        self.assertEqual('помилка', endpoint.get_text())
        self.assertEqual(('2026-01',), self.periods.list_periods(self.a))
        if environ.get('GTK_FORM_RENDER_DIR'):
            capture_modal_widths(self, confirmation.window, 'dated-provider-invalid-reading')
        self.fill(endpoint, '150')
        workflow.select_household(self.b)
        workflow.select_household(self.a)
        self.click(confirmation.save)
        self.assertIn('Робочий простір змінився', confirmation.error.get_text())
        self.assertEqual(('2026-01',), self.periods.list_periods(self.a))
        confirmation.window.destroy()
        draft.window.destroy()
        page.refresh()

        _, confirmation = preview(retiring, new)
        if environ.get('GTK_FORM_RENDER_DIR'):
            capture_modal_widths(self, confirmation.window, 'dated-provider-handoff')
        endpoint, = confirmation.entries.values()
        self.fill(endpoint, '150')
        self.click(confirmation.save)
        self.assertFalse(confirmation.window.get_visible(), confirmation.error.get_text())
        charge, = self.periods.read(self.a, '2026-02').charges
        self.assertEqual((retiring, accounts[old], Decimal('50')), (charge.service_id, charge.account_id, charge.lines[0].quantity))
        successor = page.service_id
        page.show_list()
        self.assertIn((successor, 'open'), page.controls)
        self.assertNotIn((retiring, 'open'), page.controls)

        self.now = datetime(2026, 3, 1)
        forms = []
        from gtk_ui.period_form import GtkPeriodForm

        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form

        with patch('gtk_ui.actions.GtkPeriodForm', side_effect=capture):
            app.show_readings_entry_dialog()
        form, = forms
        self.addCleanup(form.widget.get_root().destroy)
        self.assertNotIn('Дата зміни', self.rendered(form.widget))
        entries = [entry for entry in descendants(form.widget) if isinstance(entry, Gtk.Entry) and entry.get_sensitive()]
        for entry in entries:
            self.fill(entry, '180')
        self.click(self.find_button(form.widget, 'Зберегти'))
        charges = {charge.service_id: charge for charge in self.periods.read(self.a, '2026-02').charges}
        self.assertEqual((accounts[new], Decimal('30')), (charges[successor].account_id, charges[successor].lines[0].quantity))
        self.assertEqual(Decimal('80'), charges[shared].lines[0].quantity)
        self.assertEqual(Decimal('50'), charges[retiring].lines[0].quantity)
        history = next(period for period in workflow.history().periods if period.period == '2026-02')
        targets = {action.command.service_key: action.label for action in history.payment_targets if action.command}
        self.assertIn('old', targets[retiring])
        self.assertIn('new', targets[successor])
        app.show_details_view('2026-02')
        details = self.rendered(app.details.widget)
        self.assertIn('2026-02-01 — 2026-02-14', details)
        self.assertIn('2026-02-15 — 2026-02-28', details)

        self.now = datetime(2026, 4, 14)
        with patch('gtk_ui.households.services.kyiv_clock', side_effect=lambda: self.now):
            page.show_list()
            _, scheduled = preview(successor, old, 'old', '2026-04-15')
            self.assertFalse(scheduled.entries)
            if environ.get('GTK_FORM_RENDER_DIR'):
                capture_modal_widths(self, scheduled.window, 'dated-provider-scheduled')
            self.click(scheduled.save)
            self.assertFalse(scheduled.window.get_visible(), scheduled.error.get_text())
            page.show_list()
            self.assertIn((successor, 'open'), page.controls)
            key = (successor, 'final-readings', ('2026-04', False))
            self.assertNotIn(key, page.controls)
            self.now = datetime(2026, 4, 15)
            page.refresh()
            terminal = self.open(page, key)
            self.click(self.command(terminal, 'Перевірити'))
            endpoint, = [entry for field, entry in terminal.entries.items() if field != 'closure_date']
            self.fill(endpoint, '210')
            self.click(terminal.save)
            self.assertFalse(terminal.window.get_visible(), terminal.error.get_text())
            self.assertNotIn(key, page.controls)
        april, = self.periods.read(self.a, '2026-04').charges
        self.assertEqual((successor, accounts[new], Decimal('30')), (april.service_id, april.account_id, april.lines[0].quantity))

    def test_native_ordinal_provider_switch_retains_only_original_sum(self):
        self._native_provider_switch_retains_sum('1:1', '2:1')

    def _native_provider_switch_retains_sum(self, original_role, destination_role):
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
            (first, 'old', 'volume', original_role), (second, 'new', 'usage', destination_role),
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
        meters = self.make_page('meters')
        for name in ('Водомір A', 'Водомір B'):
            add = self.open(meters, 'named')
            self.choose(add.choices['service'], 'switch-water')
            self.fill(add.entries['value', 0], '0')
            self.submit(add, name=name, month='2026-02')
        installed = sorted((item for item in workflow.meter_installations(context)
                            if item.metadata.name in ('Водомір A', 'Водомір B')),
                           key=lambda item: item.snapshot.stream.stream_id)
        members = tuple(MeterCapability(item.snapshot.stream.stream_id, '1', '—') for item in installed)
        setup = ServiceSetup(self.a, first, accounts[first], 'metered', '2026-02', 'switch-water', 'Питна вода',
                             'old', submission_supplier_account_id=personal_accounts[first],
                             bindings=(MeasurementBinding('new', 'volume', original_role, '2026-02', members[:1]),))
        service = workflow.commit_service(workflow.prepare_service(setup))
        form = workflow.meter_binding_form(context, service.service_id, '2026-02')
        workflow.submit_meter_bindings(form, (replace(form.bindings[0], sources=members, operation='SUM'),))
        later = ServiceChange(self.a, service.service_id, second, accounts[second], 'metered', '2026-06', 'new',
                              submission_supplier_account_id=personal_accounts[second],
                              bindings=(MeasurementBinding(service.service_id, 'usage', destination_role, '2026-06', members, 'SUM'),))
        self.store.commit_service(self.store.prepare_service(later))
        with patch('gtk_ui.households.services.kyiv_clock', return_value=datetime(2026, 3, 1)):
            app = self.open_services_from_shell()
        with patch('gtk_ui.households.services.kyiv_clock', return_value=datetime(2026, 3, 1)):
            self.click(app.services.controls[service.service_id, 'open'])
        card = catalogue_card(app.services.widget, 'Налаштування послуги')
        self.assertIn('Старий постачальник', self.rendered(card))
        self.assertIn('Тариф: old', self.rendered(card))
        row = (service.service_id, 'switch')
        _, switch = next(catalogue_menu_items(card, 'Змінити постачальника'))
        self.assertIs(switch, app.services.controls[row])
        self.assertFalse(catalogue_inline_buttons(card, 'Змінити постачальника'))
        for generic in ('Лічильники', 'Послуги й тарифи'):
            self.assertFalse(list(catalogue_menu_items(card, generic)))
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
        self.assertNotIn('Закрити', self.rendered(cancelled.window))
        cancelled.window.close()
        self.assertFalse(cancelled.window.get_visible())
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
        source = ('source', destination_role.split(':')[0])
        self.assertEqual('', stale.choices[source].get_selected_key())
        self.assertFalse(stale.save.get_sensitive())
        self.assertEqual(before, self.native_facts())
        chosen = tuple(item.installation_id for item in installed)
        self.choose(stale.choices[source], chosen)
        self.choose(self.shell_selector(app), self.b)
        self.choose(self.shell_selector(app), self.a)
        self.click(stale.save)
        self.assertIn('Робочий простір змінився', stale.error.get_text())
        self.assertEqual('2026-03', stale.entries['month'].get_text())
        self.assertEqual(chosen, stale.choices[source].get_selected_key())
        self.assertEqual(before, self.native_facts())
        stale.window.destroy()

        from tests.gtk_surface_routes_conformance import capture_modal_widths

        valid = prepare()
        self.choose(valid.choices[source], chosen)
        if environ.get('GTK_FORM_RENDER_DIR'):
            capture_modal_widths(self, valid.window, 'provider-switch-sum')
        self.fill(valid.entries['month'], '2026-13')
        alert, = [widget for widget in descendants(valid.window) if isinstance(widget, FormFeedback)
                  and widget.get_mapped() and widget.get_text().startswith('Вкажіть дійсний місяць')]
        self.assertTrue(alert.get_focusable())
        self.assertTrue(alert.get_wrap())
        self.assertFalse(valid.save.get_sensitive())
        self.assertEqual(before, self.native_facts())
        if environ.get('GTK_FORM_RENDER_DIR'):
            capture_modal_widths(self, valid.window, 'switch-invalid-month')
        self.assertEqual(personal_accounts[first], valid.choices['submission'].get_selected_key())
        self.fill(valid.entries['month'], '2026-06')
        self.assertFalse(alert.get_mapped())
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
        self.assertEqual(('usage', destination_role, 'SUM', set(members)),
                         (binding.component_key, binding.role_key, binding.operation, set(binding.sources)))

        manual = workflow.meter_binding_form(self.workspace(workflow), service.service_id, '2026-03')
        options = {choice.sources[0] for group in manual.groups for choice in group.choices}
        self.assertTrue(set(members) <= options)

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
        for route in ('assignment', 'cease', 'resume'):
            with self.subTest(invalid_calendar=route):
                malformed = self.open(page, (service, route))
                self.fill(malformed.entries['closure_date' if route == 'cease' else 'month'], '2026-13')
                self.click(self.command(malformed, 'Перевірити') if route == 'cease' else malformed.save)
                self.assertIn('РРРР-ММ-ДД' if route == 'cease' else 'РРРР-ММ', malformed.error.get_text())
                malformed.window.destroy()
        for route, month, next_month, prepare_caption, confirm_caption in (
            ('assignment', '2026-02', '2026-03', 'Завантажити місяць', 'Зберегти призначення'),
            ('cease', '2026-02-28', '2026-03-31', 'Перевірити', 'Підтвердити завершення'),
            ('resume', '2026-06', '2026-05', 'Підготувати початкові показники', 'Відновити'),
        ):
            with self.subTest(route=route):
                field = 'closure_date' if route == 'cease' else 'month'
                if route == 'cease':
                    self.save(self.a, '2026-02', '115')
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
                future = {'resume': '2026-07', 'cease': '2026-05-31'}.get(route, '2026-05')
                editor = self.open(page, (service, route))
                prepare = self.find_button(editor.box, prepare_caption)
                self.fill(editor.entries[field], month)
                self.click(prepare)
                old = self.find_button(editor.box, confirm_caption)
                before = self.native_facts()
                if route == 'assignment':
                    self.choose(editor.choices['account'], changed_account.account_id)
                elif route == 'resume':
                    self.fill(editor.entries[('a', 'main')], '120')
                self.fill(editor.entries[field], next_month)
                self.assertFalse(old.get_sensitive())
                old.emit('clicked')
                self.drain()
                self.assertEqual(before, self.native_facts())
                self.assertTrue(editor.window.get_visible())
                self.fill(editor.entries[field], future)
                self.click(prepare)
                if route == 'cease':
                    self.assertEqual('Запланувати припинення', editor.save.get_label())
                    self.assertEqual(before, self.native_facts())
                else:
                    self.assertIn('поточний', editor.error.get_text())
                self.assertEqual(future, editor.text(field))
                if route == 'assignment':
                    self.assertEqual(changed_account.account_id, editor.key('account'))
                elif route == 'resume':
                    self.assertEqual('120', editor.text(('a', 'main')))
                self.fill(editor.entries[field], month)
                old.emit('clicked')
                self.drain()
                self.assertEqual(before, self.native_facts())
                self.assertTrue(editor.window.get_visible())
                if route == 'assignment':
                    self.fill(editor.entries[field], next_month)
                    self.click(prepare)
                    self.assertEqual(changed_account.account_id, editor.key('account'))
                    self.assertEqual(account.supplier_account_id, editor.key('submission'))
                    self.click(editor.save)
                    self.assertEqual(self.accounts[self.a].account_id,
                                     self.workflow.resolve_service(service, month).assignment.account_id)
                    self.assertEqual(changed_account.account_id,
                                     self.workflow.resolve_service(service, next_month).assignment.account_id)
                elif route == 'cease':
                    self.fill(editor.entries[field], next_month)
                    self.click(prepare)
                    endpoint, = (entry for key, entry in editor.entries.items() if key != field)
                    self.fill(endpoint, '117')
                    self.click(editor.save)
                    self.assertTrue(self.workflow.resolve_service(service, '2026-03').activity.active)
                    self.assertFalse(self.workflow.resolve_service(service, '2026-04').activity.active)
                    self.assertEqual(1, len(self.periods.read(self.a, '2026-03').charges))
                else:
                    self.fill(editor.entries[field], next_month)
                    self.click(prepare)
                    self.assertEqual('120', editor.text(('a', 'main')))
                    self.click(editor.save)
                    self.assertFalse(self.workflow.resolve_service(service, '2026-04').activity.active)
                    self.assertTrue(self.workflow.resolve_service(service, next_month).activity.active)
                    _, history = self.workflow.service_histories(service)
                    self.assertNotIn(month, {row.effective_month for row in history})
                self.assertFalse(editor.window.get_visible())

    def test_catalogue_setup_rejects_ineligible_meters_and_preserves_draft_during_installation(self):
        workflow = self.workflow
        context = self.workspace(workflow)
        provider = workflow.create_provider('Водоканал').supplier_id
        for service_id, role in (('water', '1:1'), ('unresolved', '1:1')):
            workflow.save_catalog_service_with_providers(
                CatalogServiceCommand(CatalogService(service_id, service_id)), (provider,), (),
            )
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                service_id, provider, service_id, service_id,
                (TariffComponentDefinition('usage', 'Обсяг', ChargeKind.METERED, 'м³', role,
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole(role, 'Обсяг', 'м³'),),
            ))
        self.catalogue_meter_service('gas')

        def payment_account():
            personal = workflow.create_supplier_account(context, provider, '123')
            return workflow.create_account(context, 'Вода', personal.supplier_account_id)

        def setup_command(service_id, meter, month='2026-02'):
            source = MeterCapability(meter.snapshot.stream.stream_id, meter.snapshot.stream.channels[0].channel_id, meter.snapshot.stream.channels[0].unit)
            return ServiceSetup(
                context.household_id, provider, account.account_id, 'metered', month, service_id, plan_id=service_id,
                bindings=(MeasurementBinding('new', 'usage', '1:1', month, (source,)),),
                installation_context=context,
            )

        account = payment_account()
        existing = self.meters.add_meter_installation(self.a, '2026-01', 'water', 1,
                                                      MeterMetadata('Водомір', '', (), None), (Decimal(0),))
        before = self.native_facts()
        with self.assertRaisesRegex(ValueError, 'New service affects saved household months'):
            workflow.prepare_service(setup_command('water', existing, '2026-01'))
        self.assertEqual(before, self.native_facts())

        home = workflow.create_household(context, 'Оселя без лічильників')
        workflow.select_household(home.household_id)
        context = self.workspace(workflow)
        account = payment_account()
        meter_page = self.make_page('meters')
        gas = self.open(meter_page, 'named')
        self.choose(gas.choices['service'], 'gas')
        self.fill(gas.entries['value', 0], '0')
        self.submit(gas, name='Лічильник газу', month='2026-01')
        gas_meter = next(item for item in workflow.meter_installations(context) if item.catalog_service_id == 'gas')
        with self.assertRaisesRegex(ValueError, 'сумісний лічильник'):
            workflow.prepare_service(setup_command('water', gas_meter))

        # A removed water installation does not satisfy the new connection.
        removed = self.open(meter_page, 'named')
        self.choose(removed.choices['service'], 'water')
        self.fill(removed.entries['value', 0], '1')
        self.submit(removed, name='Знятий водомір', month='2026-01')
        old = next(item for item in workflow.meter_installations(context) if item.metadata.name == 'Знятий водомір')
        removal = self.open(meter_page, (old.installation_id, 'remove'))
        self.fill(removal.entries['1'], '2')
        self.submit(removal, month='2026-01')
        before = self.native_facts()
        page = self.make_page('services')
        editor = self.open(page, 'new')
        self.fill(editor.entries['month'], '2026-02')
        self.choose(editor.choices['service'], 'water')
        self.choose(editor.choices['method'], 'metered')
        self.choose(editor.choices['plan'], 'water')
        self.assertFalse(editor.save.get_sensitive())
        with self.subTest(requirements='resource and register'):
            self.assertIn('water · Обсяг (м³)', self.rendered(editor.window))
        alerts = [widget for widget in descendants(editor.window)
                  if widget.get_mapped() and widget.get_accessible_role() == Gtk.AccessibleRole.ALERT]
        self.assertTrue(any(widget.get_focusable() and 'water · Обсяг (м³)' in widget.get_text()
                            for widget in alerts))
        self.assertNotIn('Лічильник газу', self.rendered(editor.window))
        self.assertNotIn('Знятий водомір', self.rendered(editor.window))
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, editor.window, 'connect-meter-unavailable')

        for month in ('2026-13', '2026-01', '2026-02'):
            self.fill(editor.entries['month'], month)
            self.assertFalse(editor.save.get_sensitive())
            self.assertEqual(before, self.native_facts())

        def open_installation():
            self.click(self.find_button(editor.window, 'Встановити лічильник'))
            window = next(widget for widget in getattr(Gtk.Window, 'list_toplevels')()
                          if widget.get_visible() and widget.get_transient_for() == editor.window)
            self.addCleanup(window.destroy)
            return window

        child = open_installation()
        child.close()
        self.assertEqual(before, self.native_facts())
        child = open_installation()
        save = self.find_button(child, 'Додати лічильник')
        self.click(save)
        self.assertTrue(child.get_visible())
        self.assertEqual(before, self.native_facts())

        def field(caption):
            return next(widget.get_mnemonic_widget() for widget in descendants(child)
                        if isinstance(widget, Gtk.Label) and widget.get_label() == caption)

        self.fill(field('Назва лічильника'), 'Водомір')
        self.choose(field('Послуга'), 'water')
        self.fill(field('Початковий показник зони 1'), '10')
        self.click(save)
        self.assertFalse(child.get_visible())
        self.assertEqual('2026-02', editor.text('month'))
        self.assertEqual(account.account_id, editor.key('account'))
        water = next(item for item in workflow.meter_installations(context) if item.metadata.name == 'Водомір')
        self.assertEqual('2026-02', water.snapshot.episodes[0].opening.month)
        with self.assertRaisesRegex(ValueError, 'сумісний лічильник'):
            workflow.prepare_service(setup_command('unresolved', water))
        first_plan = next(plan for plan in workflow.list_service_tariff_plans() if plan.plan_id == 'water')
        roles = ('cold:1', 'hot:1')
        workflow.create_service_tariff_plan(replace(
            first_plan, plan_id='two-water-meters', name='Холодна й гаряча вода',
            components=tuple(replace(first_plan.components[0], key=role, channel_key=role) for role in roles),
            measurement_roles=tuple(TariffMeasurementRole(role, 'Основний', 'м³') for role in roles),
        ))
        two_groups = self.open(page, 'new')
        self.fill(two_groups.entries['month'], '2026-02')
        self.choose(two_groups.choices['service'], 'water')
        self.choose(two_groups.choices['plan'], 'two-water-meters')
        with self.subTest(requirements='distinct physical meters'):
            self.assertFalse(two_groups.save.get_sensitive())
            self.assertTrue(self.find_button(two_groups.window, 'Встановити лічильник').get_mapped())
        two_groups.window.close()

        unresolved = self.open(page, 'new')
        self.fill(unresolved.entries['month'], '2026-02')
        self.choose(unresolved.choices['service'], 'unresolved')
        self.choose(unresolved.choices['method'], 'metered')
        self.choose(unresolved.choices['plan'], 'unresolved')
        self.assertIn('Немає сумісних встановлених', self.rendered(unresolved.window))
        self.assertFalse(unresolved.save.get_sensitive())
        self.assertTrue(self.find_button(unresolved.window, 'Встановити лічильник').get_mapped())
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, unresolved.window, 'connect-tariff-error')
        unresolved.window.close()

        self.choose(editor.choices['source', '1'], (water.installation_id,))
        self.fill(editor.entries['month'], '2026-01')
        self.assertNotIn(('source', '1'), editor.choices)
        self.assertFalse(editor.save.get_sensitive())
        self.fill(editor.entries['month'], '2026-02')
        self.assertEqual((water.installation_id,), editor.key(('source', '1')))
        after_install = self.native_facts()
        editor.window.close()
        self.assertEqual(after_install, self.native_facts())
        editor = self.open(page, 'new')
        self.fill(editor.entries['month'], '2026-02')
        self.choose(editor.choices['service'], 'water')
        self.choose(editor.choices['plan'], 'water')
        self.choose(editor.choices['source', '1'], (water.installation_id,))
        self.submit(editor)
        service = next(item for item in workflow.list_services() if item.catalog_service_id == 'water')
        bindings = workflow.resolve_service(service.service_id, '2026-02').measurement_bindings
        assert bindings is not None
        self.assertEqual(setup_command('water', water).bindings[0].sources, bindings[0].sources)

    def end_service(self, page, service_id, month, *, shared=False):
        if shared:
            # Supply continues under another agreement. Seed the retired agreement
            # so this scenario can exercise the native resumption controls.
            form = self.workflow.disconnection_form(service_id, month)
            self.workflow.submit_activity(form)
            page.refresh()
            return
        editor = self.open(page, (service_id, 'cease'))
        self.fill(editor.entries['closure_date'], {'2026-01': '2026-01-31', '2026-02': '2026-02-28'}[month])
        self.click(self.command(editor, 'Перевірити'))
        self.assertEqual('', editor.error.get_text())
        for key, entry in editor.entries.items():
            if key != 'closure_date':
                self.fill(entry, '120')
        self.submit(editor)

    def test_native_resumption_restores_opening_after_contiguous_draft(self):
        service_id = self.services[self.a].service_id
        self.now = datetime(2026, 3, 21)
        page = self.make_page('services')
        self.end_service(page, service_id, '2026-02')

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
        meters = self.make_page('meters')
        item, = self.workflow.meter_installations(self.workflow.context)
        self.assertTrue(item.installed)
        history = self.open(meters, (item.installation_id, 'history'))
        self.assertIn('2026-04', self.rendered(history.box))
        self.assertIn('2026-01', self.rendered(history.box))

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
        self.click(app.services.controls[service.service_id, 'open'])
        row = (service.service_id, 'cease')
        self.assertEqual('Припинити послугу', app.services.controls[row].get_label())
        self.assertIn((service.service_id, 'resume'), app.services.controls)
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
        self.assertNotIn('Закрити', self.rendered(cancelled.window))
        cancelled.window.close()
        self.assertFalse(cancelled.window.get_visible())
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

    def make_period_dialog(self, form):
        from gtk_ui.period_form import GtkPeriodForm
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
        from gtk_ui.billing_forms import GtkBilledForm, GtkPaymentForm
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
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
            for constructor in (GtkBilledForm, GtkPaymentForm):
                stack.enter_context(patch('gtk_ui.actions.' + constructor.__name__, side_effect=capture(constructor)))
            errors = stack.enter_context(patch.object(app, 'show_error_dialog'))
            stack.enter_context(patch.object(app, 'show_success_dialog'))
            def open_form(kind):
                if kind == 'payment':
                    app.open_payment_form('2026-01', service)
                elif kind == 'billed':
                    app.open_billed_form('2026-01', service)
                form = forms[-1]
                captions = {'payment': 'Підтвердити оплату', 'billed': 'Зберегти'}
                fields = {name: getattr(form, '_' + name) for name in ('amount',) if hasattr(form, '_' + name)}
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
            def account_editor(key):
                self.click(app.sidebar['services'])
                self.click(app.services.controls['accounts'])
                self.click(app.services.controls[self.accounts[self.a].account_id])
                editor = self.open(app.accounts, key)
                if key == 'adjustment':
                    editor.entries['month'].set_text('2026-01')
                self.addCleanup(editor.window.destroy)
                return editor
            self.exercise_native_financial_recovery(open_form, errors, account_editor=account_editor)

    def test_account_assignment_old_account_payment_adjustment_reversals(self):
        from tests.gtk_form_style_conformance import assert_muted_breadcrumb

        self.now = datetime(2026, 3, 21)
        app = self.build_test_shell()
        self.pages.extend((app.services, app.accounts))
        account_id = self.accounts[self.a].account_id
        service_id = self.services[self.a].service_id
        account = next(a for a in self.workflow.list_accounts() if a.account_id == account_id)
        shared = self.store.create_service(
            self.a, 'water', 'Спільна вода', '2026-02', account_id, self.plan.plan_id,
            submission_supplier_account_id=account.supplier_account_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        duplicate = self.store.create_service(
            self.a, 'water', shared.title, '2026-02', account_id, self.plan.plan_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')), sort_order=1,
        )
        duplicate = self.store.set_activity(
            self.a, duplicate.service_id, '2026-03', False, expected_revision=duplicate.revision,
        )
        self.store.set_activity(
            self.a, duplicate.service_id, '2026-05', True, expected_revision=duplicate.revision,
        )
        self.store.create_service(
            self.a, 'water', 'Майбутня вода', '2026-06', account_id, self.plan.plan_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        with patch('gtk_ui.households.services.kyiv_clock', return_value=self.now):
            self.click(app.sidebar['services'])
            self.assertIn('Спільний рахунок', self.rendered(app.services.widget))
            card = catalogue_card(app.services.widget, self.services[self.a].title)
            detail, = catalogue_inline_buttons(card, 'Детально')
            self.assertIs(detail, app.services.controls[service_id, 'open'])
            self.assertNotIsInstance(card, Gtk.Button)
            self.assertTrue(detail.has_css_class('btn-secondary'))
            self.click(detail)
            assert_muted_breadcrumb(self, app.services.box.get_first_child().title, 'Послуги оселі')
            editor = self.open(app.services, 'replace-account')
            self.choose(editor.choices['provider'], self.plan.supplier_id)
            self.submit_preview(editor, month='2026-04', title='Новий рахунок', number='00224')
            editor.entries['title'].set_text('Новий рахунок оселі')
            self.assertFalse(editor.save.get_sensitive())
            self.submit_preview(editor)
            self.click(editor.save)
            self.assertEqual('', editor.error.get_text())
            new = self.workflow.resolve_service(service_id, '2026-04').assignment.account_id
            self.assertNotEqual(account_id, new)
            self.assertEqual(account_id, self.workflow.resolve_service(service_id, '2026-03').assignment.account_id)
            self.assertIn('Запланований рахунок з 2026-04', self.rendered(app.services.widget))
            self.now = datetime(2026, 4, 21)
            with patch('gtk_ui.households.services.kyiv_clock', return_value=self.now):
                app.services.refresh()
            self.assertEqual(account_id, self.workflow.resolve_service(shared.service_id, '2026-03').assignment.account_id)
            previous = next(key for key in app.services.controls
                            if isinstance(key, tuple) and key[0] == 'account' and key[-1] == account_id)
            self.assertEqual('Попередній платіжний рахунок', previous[1])
            assignment_history = self.open(app.services, (service_id, 'history'))
            grids = [grid for grid in descendants(assignment_history.window)
                     if isinstance(grid, Gtk.Grid) and grid.has_css_class('details-grid')]
            self.assertEqual(2, len(grids))
            self.assertEqual(
                ['З місяця', 'Платіжний рахунок', 'Тариф', 'Рахунок подання показників'],
                [grids[0].get_child_at(column, 0).get_text() for column in range(4)],
            )
            self.assertEqual('Стан', grids[1].get_child_at(1, 0).get_text())
            self.assertIn('Новий рахунок оселі', grids[0].get_child_at(1, 2).get_text())
            self.assertNotIn('Закрити', self.rendered(assignment_history.window))
            assignment_history.window.close()
            self.assertFalse(assignment_history.window.get_visible())
            self.assertEqual('Деталі рахунку', app.services.controls[previous].get_label())
            self.click(app.services.controls[previous])
        self.assertEqual('service-account', app.stack.get_visible_child_name())
        self.assertTrue(app.sidebar['services'].has_css_class('sidebar-button-active'))
        self.assertIn(shared.title, self.rendered(app.accounts.widget))
        service_parent = f'Послуги оселі > {self.services[self.a].title}'
        assert_muted_breadcrumb(self, app.accounts.box.get_first_child().title, service_parent)
        related = self.rendered(app.accounts.widget)
        self.assertIn('Спільна вода №1', related)
        self.assertIn('Оплата · Подання показників', related)
        self.assertNotIn('Спільна вода №2', related)
        self.assertNotIn('Майбутня вода', related)
        self.assertNotIn('Спільний рахунок', related)
        self.now = datetime(2026, 5, 21)
        app.accounts.refresh()
        related = self.rendered(app.accounts.widget)
        self.assertIn('Спільна вода №2', related)
        self.assertIn('Спільний рахунок', related)
        self.now = datetime(2026, 4, 21)
        app.accounts.refresh()
        correction = self.open(app.accounts, 'correct')
        self.assertEqual({'title', 'number'}, set(correction.entries))
        self.assertNotIn(shared.title, self.rendered(correction.window))
        values = {'title': 'Виправлена вода'}
        if account.supplier_account_id:
            values['number'] = '00123'
        self.submit(correction, **values)
        self.assertIn('Виправлена вода', self.rendered(app.accounts.widget))
        assert_muted_breadcrumb(self, app.accounts.box.get_first_child().title, service_parent)
        self.click(app.accounts.controls['back'])
        self.assertEqual('services', app.stack.get_visible_child_name())
        self.assertEqual(f'Послуги оселі > {self.services[self.a].title}',
                         app.services.box.get_first_child().title.get_text())

        from gtk_ui.billing_forms import GtkPaymentForm

        history = next(p for p in self.workflow.history().periods if p.period == '2026-01')
        target = next(t for t in history.payment_targets
                      if t.command is not None and t.command.service_key == service_id)
        self.click(app.sidebar['history'])
        forms = []

        def capture(*args):
            form = GtkPaymentForm(*args)
            forms.append(form)
            return form

        with patch('gtk_ui.actions.GtkPaymentForm', side_effect=capture):
            self.click(self.find_button(app.history.widget, target.label))
        form, = forms
        self.assertEqual('2026-01', form._form.period)
        self.assertIsNotNone(form._form.financial_state)
        assert form._form.financial_state is not None
        self.assertEqual(account_id, form._form.financial_state.account_id)
        form.widget.get_root().destroy()
        self.click(app.sidebar['services'])
        self.click(app.services.controls['accounts'])
        assert_muted_breadcrumb(self, app.services.box.get_first_child().title, 'Послуги оселі')
        table = next(grid for grid in descendants(app.services.widget)
                     if isinstance(grid, Gtk.Grid) and grid.has_css_class('details-grid'))
        self.assertEqual(['Рахунок', 'Баланс', 'Дії'],
                         [table.get_child_at(column, 0).get_text() for column in range(3)])
        for row, identity in ((new, 'Новий рахунок оселі'), (account_id, 'Виправлена вода')):
            control = app.services.controls[row]
            self.assertIs(table, control.get_parent())
            self.assertEqual('Деталі рахунку', control.get_label())
            self.click(control)
            self.assertIn(identity, app.accounts.box.get_first_child().title.get_text())
            assert_muted_breadcrumb(self, app.accounts.box.get_first_child().title,
                                   'Послуги оселі > Рахунки оселі')
            if row == new:
                self.click(app.accounts.controls['back'])
                self.assertEqual('services', app.stack.get_visible_child_name())
                self.assertEqual('Послуги оселі > Рахунки оселі',
                                 app.services.box.get_first_child().title.get_text())
                self.assertIn(account_id, app.services.controls)
                table = app.services.controls[account_id].get_parent()
        payment = self.open(app.accounts, 'payment')
        self.submit(payment, amount='50', date='2026-02-21', month='2026-01')
        fact, = self.workflow.account_payments(self.workflow.context, account_id)
        self.assertEqual(Decimal('-73'), self.workflow.account_settlement(account_id).balance)
        expander = next(node for node in descendants(app.accounts.widget) if isinstance(node, Gtk.Expander))
        self.assertFalse(expander.get_expanded())
        expander.activate()
        self.assertTrue(expander.get_expanded())
        self.choose(app.accounts.period_filter, '2026-01')
        self.choose(app.accounts.operation_filter, 'adjustment')
        self.assertIn('За цими фільтрами операцій немає', self.rendered(app.accounts.widget))
        self.choose(app.accounts.operation_filter, 'payment')
        expander.activate()
        self.assertFalse(expander.get_expanded())
        self.assertEqual('Фільтри · Активні', expander.get_label())
        reverse = self.open(app.accounts, ('payment', fact.fact_id, 'reverse'))
        self.submit(reverse, reason='Повторний платіж')
        self.assertEqual('payment', app.accounts.operation_filter.get_selected_key())
        self.assertEqual('2026-01', app.accounts.period_filter.get_selected_key())
        expander = next(node for node in descendants(app.accounts.widget) if isinstance(node, Gtk.Expander))
        self.assertFalse(expander.get_expanded())
        self.assertEqual('Фільтри · Активні', expander.get_label())
        self.assertNotIn(('payment', fact.fact_id, 'reverse'), app.accounts.controls)
        details = self.open(app.accounts, ('payment', fact.fact_id, 'details'))
        self.assertIn('Повторний платіж', self.rendered(details.window))
        details.window.destroy()
        self.assertEqual(Decimal('-123'), self.workflow.account_settlement(account_id).balance)
        self.choose(app.accounts.operation_filter, '')
        for direction, expected in (('credit', '-113'), ('debt', '-123')):
            editor = self.open(app.accounts, 'adjustment')
            self.choose(editor.choices['direction'], direction)
            self.submit(editor, amount='10', reason='Звірка', month='2026-01')
            self.assertEqual(Decimal(expected), self.workflow.account_settlement(account_id).balance)
        stale = self.open(app.accounts, 'payment')
        self.choose(app.household_selector.view.selector, self.b)
        self.choose(app.household_selector.view.selector, self.a)
        stale.entries['amount'].set_text('40')
        self.click(stale.save)
        self.assertTrue(stale.error.get_text())
        self.assertEqual('40', stale.entries['amount'].get_text())
        self.assertEqual(Decimal('-123'), self.workflow.account_settlement(account_id).balance)
        stale.window.destroy()

        # Migrated payments retain their source dates, including missing dates.
        self.conn.executemany(
            'INSERT INTO household_payments (fact_id, household_id, account_id, effective_month, amount, paid_date)'
            ' VALUES (?, ?, ?, ?, ?, ?)',
            [('imported-dated', self.a, account_id, '2025-12', '7', '2026-02-14'),
             ('imported-undated', self.a, account_id, '2025-11', '3', None)],
        )
        self.conn.commit()
        self.click(app.sidebar['services'])
        self.click(app.services.controls['accounts'])
        self.click(app.services.controls[account_id])
        ledger = self.rendered(app.accounts.widget)
        self.assertLess(ledger.index('2026-02-14'), ledger.index('Невідома'))
        self.assertNotIn('imported-dated', ledger)
        self.choose(app.accounts.period_filter, '2025-12')
        ledger = self.rendered(app.accounts.widget)
        self.assertIn('2026-02-14', ledger)
        self.assertNotIn('Невідома', ledger)
        self.assertIn('Борг 113.00 грн', ledger)


    def test_service_account_controls_cover_future_assignment_and_malformed_amounts(self):
        self.now = datetime(2026, 2, 21)
        app = self.build_test_shell()
        self.pages.extend((app.services, app.accounts))
        account = self.accounts[self.a]
        service = self.store.create_service(
            self.a, 'water', 'Майбутня послуга', '2026-04', account.account_id, self.plan.plan_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        with patch('gtk_ui.households.services.kyiv_clock', return_value=self.now):
            self.click(app.sidebar['services'])
            choice = app.services.controls[service.service_id, 'open']
            with self.subTest('The service card has a detail action'):
                card = catalogue_card(app.services.widget, service.title)
                self.assertNotIsInstance(card, Gtk.Button)
                self.assertIn('На поточний місяць послугу не налаштовано', self.rendered(card))
                self.assertEqual([choice], list(catalogue_inline_buttons(card, 'Детально')))
            self.click(choice)
            with self.subTest('Future account replacement'):
                self.assertIn('Запланований рахунок з 2026-04', self.rendered(app.services.widget))
                self.assertIn('replace-account', app.services.controls)
                editor = self.open(app.services, 'replace-account')
                self.assertEqual('2026-04', editor.entries['month'].get_text())
                self.choose(editor.choices['provider'], self.plan.supplier_id)
                self.submit_preview(editor, title='Запланований рахунок', number='00033')
                self.submit(editor)
                self.assertNotEqual(account.account_id, self.workflow.resolve_service(
                    service.service_id, '2026-04').assignment.account_id)
        self.click(app.sidebar['services'])
        self.click(app.services.controls['accounts'])
        self.click(app.services.controls[account.account_id])
        for key in ('payment', 'adjustment'):
            with self.subTest(key):
                editor = self.open(app.accounts, key)
                self.fill(editor.entries['amount'], 'помилка')
                if key == 'adjustment':
                    self.fill(editor.entries['reason'], 'Звірка')
                before = self.native_facts()
                self.click(editor.save)
                self.assertEqual("Введіть невід'ємне число", editor.error.get_text())
                self.assertEqual('помилка', editor.entries['amount'].get_text())
                self.assertEqual(before, self.native_facts())
                editor.window.destroy()

    def submit_preview(self, editor, **values):
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.click(self.find_button(editor.window, 'Переглянути зміну'))
        self.assertEqual('', editor.error.get_text())
        self.assertTrue(editor.save.get_sensitive())

    def test_native_saved_role_report_clipboard(self):
        from unittest.mock import Mock
        household, service, account, plan = self.saved_role_fixture()
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.household_selector.refresh()
        self.choose(app.household_selector.view.selector, household)
        effects = Mock()
        app.effects = effects
        def observe():
            before = self.native_facts()
            app.open_dashboard_details('2026-01')
            text = self.rendered(app.details.widget)
            for literal in ('Ніч', 'День', '100', '250', '50.00'):
                self.assertIn(literal, text)
            self.assertNotIn('999', text)
            from gtk_ui.reporting_forms import GtkQuickReport
            reports = []
            def capture(*args):
                report = GtkQuickReport(*args)
                reports.append(report)
                return report
            with patch('gtk_ui.actions.GtkQuickReport', side_effect=capture):
                app.open_quick_report('2026-01')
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
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.effects = effects
        observe()

    def test_native_retained_navigation_and_clipboard(self):
        from unittest.mock import Mock

        from gtk_ui.reporting_forms import GtkQuickReport
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.history.refresh()
        buttons = [
            self.find_button(app.dashboard.widget, 'Детально'),
            self.find_button(app.dashboard.widget, 'Швидкий звіт'),
            self.find_button(app.history.widget, 'Детально'),
            self.find_button(app.history.widget, 'Експорт'),
        ]
        buttons.append(next(b for b in descendants(app.dashboard.widget) if isinstance(b, Gtk.Button) and b.get_tooltip_text() == 'Копіювати суму'))
        app.effects = Mock()
        reports = []
        def capture(*args):
            report = GtkQuickReport(*args)
            reports.append(report)
            return report
        with patch('gtk_ui.actions.GtkQuickReport', side_effect=capture), patch.object(app, 'show_error_dialog') as errors:
            app.open_quick_report('2026-01')
            copy = next(b for b in descendants(reports[-1].widget) if isinstance(b, Gtk.Button))
            self.click(copy)
            app.effects.copy.assert_called_once_with('110')
            for transition in ('b', 'a', 'reselect'):
                if transition == 'reselect':
                    self.workflow.select_household(self.a)
                else:
                    self.choose(app.household_selector.view.selector, self.b if transition == 'b' else self.a)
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
            app.open_quick_report('2026-01')
            fresh = next(b for b in descendants(reports[-1].widget) if isinstance(b, Gtk.Button))
            self.click(fresh)
            app.effects.copy.assert_called_once_with('107')
        for window in list(cast(Any, Gtk.Window).get_toplevels()):
            if window != app.win:
                window.destroy()

    def test_native_retained_history_authority(self):
        from gtk_ui.history import GtkHistory
        from tests.parity.history_cases import StubHistoryWorkflow

        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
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

    def test_native_period_distinguishes_equal_meter_and_zone_names(self):
        context = self.workspace(self.workflow)
        provider = self.workflow.create_provider('Постачальник').supplier_id
        self.workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('multimeter', 'Електроенергія')), (provider,), (),
        )
        unit = 'кВт·год'
        self.workflow.create_service_tariff_plan(ServiceTariffPlan(
            'multimeter-plan', provider, 'multimeter', 'Тариф',
            tuple(TariffComponentDefinition(key, title, ChargeKind.METERED, unit, f'1:{key}',
                                            (TariffRateDefinition('2026-01-01', Decimal(2)),))
                  for key, title in (('1', 'Ніч'), ('2', 'День'))),
            (TariffMeasurementRole('1:1', 'Ніч', unit), TariffMeasurementRole('1:2', 'День', unit)),
        ))
        supplier = self.workflow.create_supplier_account(context, provider, 'Мій рахунок')
        account = self.workflow.create_account(context, 'Рахунок', supplier.supplier_account_id)
        meters = [
            self.workflow.add_meter_installation(
                context, '2026-02', 'multimeter', 2, MeterMetadata('Мій лічильник', '', (), None),
                (Decimal(10), Decimal(20)),
            )
            for _ in range(2)
        ]
        page = self.make_page('meters')
        for number, meter in enumerate(meters, 1):
            caption = f'Мій лічильник №{number}'
            self.assertIn(caption, self.rendered(page.widget))
            removal = self.open(page, (meter.installation_id, 'remove'))
            self.assertIn(caption, self.rendered(removal.box))
            removal.window.destroy()
        bindings = tuple(MeasurementBinding(
            'new', number, f'1:{number}', '2026-02',
            tuple(MeterCapability(meter.snapshot.stream.stream_id, number, '—') for meter in meters), 'SUM',
        ) for number in ('1', '2'))
        setup = ServiceSetup(
            self.a, provider, account.account_id, 'metered', '2026-02', 'multimeter', 'Електроенергія',
            'multimeter-plan', submission_supplier_account_id=supplier.supplier_account_id,
            bindings=tuple(replace(binding, sources=binding.sources[:1], operation='single') for binding in bindings),
        )
        service = self.workflow.commit_service(self.workflow.prepare_service(setup))
        form = self.workflow.meter_binding_form(context, service.service_id, '2026-02')
        self.workflow.submit_meter_bindings(form, tuple(
            replace(current, sources=binding.sources, operation='SUM')
            for current, binding in zip(form.bindings, bindings, strict=True)
        ))
        self.now = datetime(2026, 3, 21)
        app = self.build_test_shell()
        app.show_readings_entry_dialog('2026-02')
        dialog = next(window for window in cast(Any, Gtk.Window).get_toplevels()
                      if window.get_transient_for() == app.win and window.get_visible()
                      and window.get_title() == 'Редагування показників')
        self.addCleanup(dialog.destroy)
        def assert_meter_labels(window):
            labels = self.rendered(window)
            for meter_number in (1, 2):
                for zone in ('Ніч', 'День'):
                    self.assertIn(f'Мій лічильник №{meter_number} · {zone} ({unit})', labels)

        assert_meter_labels(dialog)
        for entry in descendants(dialog):
            if isinstance(entry, Gtk.Entry) and entry.get_sensitive():
                self.fill(entry, '120')
        self.click(self.find_button(dialog, 'Зберегти'))
        self.assertFalse(dialog.get_visible())
        app.show_readings_entry_dialog('2026-02')
        correction = next(window for window in cast(Any, Gtk.Window).get_toplevels()
                          if window.get_transient_for() == app.win and window.get_visible()
                          and window.get_title() == 'Редагування показників')
        self.addCleanup(correction.destroy)
        assert_meter_labels(correction)
        self.assertTrue(self.find_button(correction, 'Зберегти').get_sensitive())

    def test_native_partial_period_can_complete_ordinary_entry(self):
        from datetime import date

        from adapters.household_ledger import HouseholdLedger
        from core.metering import MonthlyReading

        installed, = self.meters.list_streams(self.a)
        retiring = self.services[self.a].service_id
        self.prepare_native_recovery()
        self.store.disconnect_service(self.a, retiring, '2026-02', expected_revision=0)
        self.save_reading(
            'a', installed.episodes[0].episode_id, MonthlyReading('2026-02', self.values('120')),
            expected_revision=installed.revision,
        )
        terminal = self.periods.prepare_terminal(self.a, retiring, date(2026, 2, 28), resource_stop=False)
        self.periods.commit_terminal(terminal, ())
        HouseholdLedger(self.store, self.a).update_billed('2026-02', retiring, Decimal(0))
        self.now = datetime(2026, 3, 21)
        app = self.build_test_shell()
        app.show_readings_entry_dialog()
        dialog = next(window for window in cast(Any, Gtk.Window).get_toplevels()
                      if window.get_transient_for() == app.win and window.get_visible())
        self.addCleanup(dialog.destroy)
        def visible_button(caption):
            return next(widget for widget in descendants(dialog)
                        if isinstance(widget, Gtk.Button) and widget.get_mapped() and widget.get_label() == caption)

        self.assertIn('Fresh meter', self.rendered(dialog))
        self.click(visible_button('Збережені показники'))
        self.assertFalse(visible_button('Зберегти').get_sensitive())
        self.click(visible_button('Нові показники'))
        entries = [entry for entry in descendants(dialog)
                   if isinstance(entry, Gtk.Entry) and entry.get_sensitive() and entry.get_mapped()]
        entry, = entries
        self.fill(entry, '120')
        self.click(visible_button('Зберегти'))
        self.assertFalse(dialog.get_visible())
        self.assertEqual(2, len(self.periods.read(self.a, '2026-02').charges))

    def test_native_period_validation_recovery(self):
        from gtk_ui.period_form import GtkPeriodForm
        self.prepare_native_recovery()
        self.now = datetime(2026, 3, 21)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        forms = []
        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form
        with patch('gtk_ui.actions.GtkPeriodForm', side_effect=capture), patch.object(app, 'show_error_dialog') as errors, patch.object(app, '_apply_refreshes', wraps=app._apply_refreshes) as refreshed:
            app.show_readings_entry_dialog('2026-02')
            self.exercise_native_period_recovery(forms[-1], lambda: errors.called, lambda: refreshed.called)

    def test_native_imported_reading_correction(self):
        from tests.test_household_migration_metering import MigrationMeteringTests

        fixture = MigrationMeteringTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.prepare_imported_reading_correction()
        now = [datetime(2026, 7, 10)]
        workflow = build_desktop_workflow(fixture.factory, clock=lambda: now[0])
        workflow.select_household(fixture.household)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()

        def open_dialog(period=None, width=520):
            if period:
                app.show_readings_entry_dialog(period)
            else:
                app.show_readings_entry_dialog()
            dialog = next(window for window in cast(Any, Gtk.Window).get_toplevels()
                          if window.get_transient_for() == app.win and window.get_visible())
            dialog.set_default_size(width, 620)
            self.addCleanup(dialog.destroy)
            entries = [item for item in descendants(dialog) if isinstance(item, Gtk.Entry)]
            save = self.find_button(dialog, 'Зберегти')
            return dialog, entries, save

        app.show_details_view('2026-06')
        with patch.object(app, 'show_error_dialog') as errors:
            dialog, entries, save = open_dialog()
            water = next(entry for entry in entries if entry.get_sensitive() and entry.get_text() == '105.5')
            locked = next(entry for entry in entries if entry.get_text() == '250.0')
            self.assertTrue(water.get_sensitive())
            self.assertFalse(locked.get_sensitive())
            self.assertIn(locked.get_tooltip_text(), self.rendered(dialog))
            self.fill(water, 'bad')
            self.click(save)
            errors.assert_called_once()
            self.assertEqual('bad', water.get_text())
            self.assertTrue(dialog.get_visible())
            self.fill(water, '106')
            self.click(save)
            self.assertFalse(dialog.get_visible())
            self.assertIn('106', self.rendered(app.details.widget))

            stale, entries, save = open_dialog(width=680)
            water = next(entry for entry in entries if entry.get_text() in ('106', '106.0'))
            self.fill(water, '107')
            workflow.select_household(fixture.household)
            self.click(save)
            self.assertEqual(2, errors.call_count)
            self.assertFalse(save.get_sensitive())
            self.assertEqual('107', water.get_text())
            stale.destroy()

            now[0] = datetime(2026, 8, 1)
            dialog, entries, save = open_dialog('2026-06', width=680)
            self.assertFalse(any(entry.get_sensitive() for entry in entries))
            self.assertFalse(save.get_sensitive())
            self.assertIn('Виправлення доступне лише за попередній календарний місяць',
                          self.rendered(dialog))
            dialog.destroy()

            dialog, _, save = open_dialog('2026-05')
            self.assertFalse(save.get_sensitive())
            self.assertIn('За цей місяць немає підтверджених збережених показників',
                          self.rendered(dialog))

    def test_shell_creation_selection_and_stale_service_creation(self):
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
        self.click(app.household_management.view.controls['new'])
        editor = app.household_management.view.dialogs[-1]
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
        self.choose(app.household_selector.view.selector, self.a)
        self.click(app.sidebar['services'])
        context = self.workspace(self.workflow)
        provider = self.workflow.create_provider('Synthetic water').supplier_id
        self.workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('stale-water', 'Stale')), (provider,), (),
        )
        personal = self.workflow.create_supplier_account(context, provider, '123')
        account = self.workflow.create_account(context, 'Water', personal.supplier_account_id)
        retained = self.open(app.services, 'new')
        self.choose(retained.choices['service'], 'stale-water')
        self.choose(retained.choices['method'], 'monthly_amount')
        self.choose(retained.choices['account'], account.account_id)
        self.fill(retained.entries['month'], '2026-02')
        before = self.native_facts()
        self.choose(app.household_selector.view.selector, created.household_id)
        self.assertEqual((), self.workflow.list_services())
        self.choose(app.household_selector.view.selector, self.a)
        self.click(retained.save)
        self.assertIn('Робочий простір змінився', retained.error.get_text())
        self.assertEqual(before, self.native_facts())
        retained.window.destroy()
        self.choose(app.household_selector.view.selector, self.a)
        self.assertEqual(self.a, self.workflow.context.household_id)

    def test_empty_month_shell_save_and_stale_dialog(self):
        from gtk_ui.period_form import GtkPeriodForm

        self.now = datetime(2026, 3, 21)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.choose(app.household_selector.view.selector, MANAGEMENT_CHOICE)
        self.click(app.household_management.view.controls['new'])
        self.submit(app.household_management.view.dialogs[-1], name='Empty')
        household = next(h.household_id for h in self.workflow.list_households() if h.name == 'Empty')
        self.choose(app.household_selector.view.selector, household)
        forms = []
        def capture(*args):
            form = GtkPeriodForm(*args)
            forms.append(form)
            return form
        with patch('gtk_ui.actions.GtkPeriodForm', side_effect=capture):
            app.show_readings_entry_dialog('2026-02')
            self.assertEqual({}, forms[-1]._entries)
            self.click(forms[-1]._save)
            self.assert_empty_month_facts(household, True)
            self.assertIn('Початок роботи', self.rendered(app.dashboard.widget))
            app.show_readings_entry_dialog('2026-02')
            self.assertFalse(forms[-1]._save.get_sensitive())
            self.now = datetime(2026, 4, 21)
            app.show_readings_entry_dialog('2026-03')
            retained = forms[-1]
            self.choose(app.household_selector.view.selector, self.b)
            errors = []
            with patch.object(app, 'show_error_dialog', side_effect=lambda *args: errors.append(args)):
                self.click(retained._save)
            self.assertTrue(errors)
            self.assertFalse(retained._save.get_sensitive())
            self.assertEqual(0, self.conn.execute("SELECT count(*) FROM household_periods WHERE month='2026-03'").fetchone()[0])
        for form in forms:
            window = form.widget.get_root()
            if isinstance(window, Gtk.Window) and window.get_transient_for() == app.win:
                window.destroy()

    def test_old_persisted_selection_keeps_shell_neutral_until_choice(self):
        from composition import build_desktop_workflow

        self.conn.execute("UPDATE household_workspace_state SET workspace_kind='legacy', household_id=NULL")
        self.conn.commit()
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        selector = self.shell_selector(app)
        self.assertIsNone(selector.get_selected_key())
        self.assertEqual('Оберіть оселю', selector.get_selected_item().get_string())
        self.assertNotIn('', selector._keys)
        self.assertFalse(app.btn_readings.get_sensitive())
        self.assertIn('Оберіть оселю', app.dashboard_warning.get_label())
        selector.set_selected(selector.get_model().get_n_items() - 2)
        self.assertIsNone(selector.get_selected_key())
        self.assertEqual('Оберіть оселю', selector.get_selected_item().get_string())
        with patch.object(self.workflow, 'select_household', side_effect=HouseholdError('Вибір відхилено')):
            self.choose(selector, self.a)
        self.assertIsNone(selector.get_selected_key())
        self.assertEqual('Оберіть оселю', selector.get_selected_item().get_string())
        self.assertIn('Вибір відхилено', app.household_selector.view.error.get_text())
        self.assertFalse(app.btn_readings.get_sensitive())
        self.choose(selector, self.a)
        self.assertTrue(app.btn_readings.get_sensitive())
        self.assertEqual(self.a, self.workflow.context.household_id)

    def test_sidebar_bundled_symbolic_route_images(self):
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.win.present()
        self.drain()
        buttons = dict(zip(('dashboard','history','catalogue','meters','services'),
                           (app.sidebar['dashboard'],app.sidebar['history'],app.sidebar['catalogue'],app.sidebar['meters'],app.sidebar['services'])))
        self.assertEqual(['dashboard'], [key for key, button in buttons.items() if button.has_css_class('sidebar-button-active')])
        for route, button in buttons.items():
            self.click(button)
            self.assertEqual(route, app.stack.get_visible_child_name())
            for key, candidate in buttons.items():
                image = candidate.get_child().get_first_child()
                self.assertIsInstance(image, Gtk.Image)
                self.assertEqual(18, image.get_pixel_size())
                self.assertTrue(image.get_paintable().get_file().get_basename().endswith('-symbolic.svg'))
                self.assertEqual(key == route, candidate.has_css_class('sidebar-button-active'))
        app.switch_tab('dashboard')
        app.show_details_view('2026-01')
        self.assertEqual(['history'], [key for key, button in buttons.items() if button.has_css_class('sidebar-button-active')])
        app.close_details()
        self.assertTrue(app.sidebar['dashboard'].has_css_class('sidebar-button-active'))

    def test_real_shell_navigation_destinations_scoped_reports_and_locked_month(self):
        # January is saved for both households. In March, February's missing
        # endpoint triggers a reminder while the dashboard still shows January.
        workflow = build_desktop_workflow(
            self.store.connection_factory, clock=lambda: datetime(2026, 3, 21),
        )
        workflow.select_household(self.a)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        for key in ('catalogue', 'meters', 'services', 'history', 'dashboard'):
            self.click(app.sidebar[key])
            self.assertEqual(key, app.stack.get_visible_child_name())
        dashboard_text = self.rendered(app.dashboard.widget)
        self.assertIn('Потрібні показники', dashboard_text)
        self.assertIn('Water: потрібні показники за 2026-02', dashboard_text)
        self.assertIn('Показник: 110', dashboard_text)
        self.assertIn('Особовий рахунок: same text', dashboard_text)
        self.assertIn('0.00 грн', self.rendered(app.history.widget))
        app.show_details_view('2026-01')
        self.assertIn('123.00', self.rendered(app.details.widget))
        from gtk_ui.period_form import GtkPeriodForm
        locked = GtkPeriodForm(workflow.period_form('2026-01'), lambda _c: self.fail('Locked fields submitted'), lambda: None)
        self.assertFalse(locked._save.get_sensitive())
        from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport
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
        self.choose(app.household_selector.view.selector, self.b)
        app.show_details_view('2026-01')
        self.assertIn('87.00', self.rendered(app.details.widget))
        self.assertNotIn('123.00', self.rendered(app.details.widget))

    def test_stale_retained_dashboard_action(self):
        from application.desktop.contract import ActionKey
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        errors = []
        with patch.object(app, 'show_error_dialog', side_effect=lambda _t, message: errors.append(message)):
            action = next(a for c in self.workflow.dashboard().cards for a in c.actions if a.key is ActionKey.SKIP)
            retained = self.find_button(app.dashboard.widget, action.label)
            self.choose(app.household_selector.view.selector, self.b)
            self.click(retained)
            self.assertTrue(errors)

    def test_initial_absence_provider_bill_payment_and_stale_financial_forms(self):
        from core.metering import MeasurementChannel
        from core.payments import PaymentAmountChoice
        from gtk_ui.billing_forms import GtkBilledForm, GtkPaymentForm
        context = self.workflow.context
        stream = self.workflow.create_stream(context, (MeasurementChannel('main', 'main', 'м³'),))
        identity = stream.stream.stream_id
        service = self.workflow.create_service(context, 'water', 'Absent meter', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', identity, 'main'), ('drainage', identity, 'main')))
        meters = self.make_page('meters')
        self.assertFalse(any(item.snapshot.stream.stream_id == identity for item in
                             self.workflow.meter_installations(context)))
        self.assertNotIn(identity, self.rendered(meters.widget))
        from gtk_ui.period_form import GtkPeriodForm
        self.now = datetime(2026, 3, 21)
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

    def test_onboarding_real_controls_duplicates_cancel_validation_and_restart(self):
        workflow = self.workflow
        home = workflow.create_household(self.workspace(workflow), 'Оселя з двома підключеннями')
        workflow.select_household(home.household_id)
        context = self.workspace(workflow)
        provider = workflow.create_provider('Мережа').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('internet', 'Інтернет')), (provider,), (),
        )
        personal = workflow.create_supplier_account(context, provider, '123')
        workflow.create_account(context, 'Інтернет', personal.supplier_account_id)
        page = self.make_page('services')
        before = self.native_facts()
        editor = self.open(page, 'new')
        self.choose(editor.choices['method'], 'monthly_amount')
        for month in ('2026-13', '2026-02', '2026-13'):
            self.fill(editor.entries['month'], month)
            self.assertEqual(month == '2026-02', editor.save.get_sensitive())
            self.assertEqual(month, editor.text('month'))
            self.assertEqual(before, self.native_facts())
        editor.window.close()
        self.assertEqual(before, self.native_facts())
        for _ in range(2):
            editor = self.open(page, 'new')
            self.choose(editor.choices['method'], 'monthly_amount')
            self.fill(editor.entries['month'], '2026-02')
            self.submit(editor)
        identities = {service.service_id for service in workflow.list_services()}
        self.assertEqual(2, len(identities))
        restarted = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        self.assertEqual(home.household_id, self.workspace(restarted).household_id)
        self.assertEqual(identities, {service.service_id for service in restarted.list_services()})
        self.assertEqual((), restarted.list_streams())
        self.assert_empty_month_facts(home.household_id, saved=False)

    def observe_native_outputs(self, period):
        from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport

        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        self.click(app.sidebar['history'])
        self.click(app.sidebar['dashboard'])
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

    def test_duplicate_service_stream_binding_install_remove_and_history(self):
        self.catalogue_meter_service('electricity')
        page = self.make_page('meters')
        editor = self.open(page, 'named')
        for key, value in (('name', 'Лічильник для перевірки'), ('serial', 'A12'),
                           ('month', '2026-02'), ('installed', '2026-02-01')):
            self.fill(editor.entries[key], value)
        before = self.native_facts()
        for _ in range(2):
            self.click(editor.save)
            self.assertIn('числові показники', editor.error.get_text())
            self.assertEqual('A12', editor.text('serial'))
            self.assertEqual(before, self.native_facts())
        self.fill(editor.entries['value', 0], '4')
        self.submit(editor)
        meter = next(item for item in self.workflow.meter_installations(self.workflow.context)
                     if item.metadata.serial_number == 'A12')
        identity = meter.installation_id
        self.assertIn('Зона 1: 4', [node.get_text() for node in descendants(page.widget)
                                   if isinstance(node, Gtk.Label)])
        edit = self.open(page, (identity, 'edit'))
        self.submit(edit, name='Оновлена назва')
        removal = self.open(page, (identity, 'remove'))
        self.fill(removal.entries[meter.snapshot.stream.channels[0].channel_id], '5')
        self.submit(removal, month='2026-02')
        self.assertEqual(1, page.tabs.get_current_page())
        self.assertNotIn((identity, 'remove'), page.controls)
        history = self.open(page, (identity, 'history'))
        grid, = [node for node in descendants(history.box)
                 if isinstance(node, Gtk.Grid) and node.has_css_class('details-grid')]
        self.assertEqual(('Місяць', 'Показники', 'Зона 1'),
                         tuple(grid.get_child_at(column, 0).get_text() for column in range(3)))
        self.assertIsNone(grid.get_child_at(3, 0))
        text = self.rendered(history.box)
        self.assertIn('Оновлена назва', self.rendered(history.window))
        self.assertLess(text.index('Кінцеві'), text.index('Початкові'))

    def test_meter_history_keeps_all_zone_columns_visible(self):
        from subprocess import run

        from gi.repository import Gdk

        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle

        install_application_styles(Gdk.Display.get_default())
        self.catalogue_meter_service('electricity')
        context = self.workspace(self.workflow)
        zones = tuple(f'Зона {number}' for number in range(1, 61))
        readings = tuple(Decimal(1000 + number) for number in range(1, 61))
        meter = self.workflow.add_meter_installation(
            context, '2026-01', 'electricity', len(zones),
            MeterMetadata('Багатозонний лічильник', '', (), None), readings,
        )
        app = self.build_test_shell()
        app.meters.refresh()

        for width, height in ((1024, 700), (1200, 800)):
            with self.subTest(shell_width=width):
                app.win.set_default_size(width, height)
                app.win.present()
                settle()
                editor = self.open(app.meters.view, (meter.installation_id, 'history'))
                self.addCleanup(editor.window.destroy)
                settle()
                viewport = editor.page.widget
                self.assertLessEqual(editor.window.get_width(), app.win.get_width() - 48)
                grids = [node for node in descendants(editor.box)
                         if isinstance(node, Gtk.Grid) and node.has_css_class('details-grid')]
                columns = []
                for grid in grids:
                    self.assertEqual('Місяць', grid.get_child_at(0, 0).get_text())
                    self.assertEqual('Показники', grid.get_child_at(1, 0).get_text())
                    self.assertEqual('2026-01', grid.get_child_at(0, 1).get_text())
                    self.assertEqual('Початкові', grid.get_child_at(1, 1).get_text())
                    ok, bounds = grid.compute_bounds(viewport)
                    self.assertTrue(ok)
                    self.assertGreaterEqual(bounds.get_x(), 0)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), viewport.get_width())
                    column = 2
                    while header := grid.get_child_at(column, 0):
                        columns.append((header.get_text(), grid.get_child_at(column, 1).get_text()))
                        column += 1
                self.assertEqual(list(zip(
                    zones, map(str, readings), strict=True,
                )), columns)

                artifact = environ.get('GTK_FORM_RENDER_DIR')
                if artifact:
                    run(['import', '-window', str(window_xid(editor.window)),
                         f'{artifact}/meter-history-{width}-first.png'], check=True)
                adjustment = viewport.get_vadjustment()
                adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                settle()
                close = self.find_button(editor.window, 'Закрити')
                for widget in (grids[-1], close):
                    ok, bounds = widget.compute_bounds(viewport)
                    self.assertTrue(ok)
                    self.assertGreaterEqual(bounds.get_y(), 0)
                    self.assertLessEqual(bounds.get_y() + bounds.get_height(), viewport.get_height())
                if artifact:
                    run(['import', '-window', str(window_xid(editor.window)),
                         f'{artifact}/meter-history-{width}-last.png'], check=True)
                self.click(close)

    def test_tariff_list_exposes_all_dated_rates_without_opening_editor(self):
        plan = self.store.create_plan('water', 'Schedule fixture', rates={
            'supply': (TariffRateDefinition('2025-12-01', Decimal('1.23450')),
                       TariffRateDefinition('2026-01-01', Decimal('0')),
                       TariffRateDefinition('2026-03-01', None)),
            'drainage': (),
            'subscription': (TariffRateDefinition('2027-01-01', Decimal('7.8900')),),
        })
        page = self.make_page('tariffs')
        card = catalogue_card(page.widget, plan.name)

        def check_schedule(root):
            grid, = [node for node in descendants(root)
                     if isinstance(node, Gtk.Grid) and node.has_css_class('details-grid')]
            def row(index):
                return tuple(grid.get_child_at(column, index).get_text() for column in range(4))

            self.assertEqual(('Складова', 'Діє з', 'Ставка', 'Одиниця'), row(0))
            expected = (
                ('supply', '2025-12-01', '1.23450', 'грн/м³'),
                ('supply', '2026-01-01', '0', 'грн/м³'),
                ('supply', '2026-03-01', 'не задано', 'грн/м³'),
                ('drainage', '—', 'не задано', 'грн/м³'),
                ('subscription', '2027-01-01', '7.8900', 'грн/місяць'),
            )
            titles = {component.key: component.title for component in plan.components}
            self.assertCountEqual([(titles[key], date, rate, unit) for key, date, rate, unit in expected],
                                  [row(index) for index in range(1, 6)])
            self.assertIsNone(grid.get_child_at(0, 6))

        check_schedule(card)
        self.assertEqual([], page.dialogs)
        editor = self.open(page, plan.plan_id)
        check_schedule(editor.window)
        editor.window.close()

    def test_embedded_accounts_tariffs_have_one_scroll_owner_and_transient_editors(self):
        from tests.gtk_layout_polish_conformance import (
            allocate_stack,
            bounds,
            exact_stack_host,
        )

        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window(title='Synthetic single scroll regression')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.stack.set_transition_duration(0)
        exact_stack_host(app)
        empty = self.store.create_household('Synthetic empty embedding').household_id
        retained_boxes = {}
        for selected in (self.a, self.b, self.a, empty, self.a):
            self.choose(app.household_selector.view.selector, selected)
            self.click(app.sidebar['services'])
            adapter = app.services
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
            self.click(app.sidebar['catalogue'])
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
        for route, command, key in (('services', app.sidebar['services'], 'supplier'),
                                    ('meters', app.sidebar['meters'], 'named')):
            self.click(command)
            page = app.meters.view if route == "meters" else app.services
            if route == 'services':
                self.click(page.controls['accounts'])
            editor = self.open(page, key)
            self.addCleanup(editor.window.destroy)
            self.assertIs(editor.window.get_transient_for(), app.win)
            if route == 'services':
                editor.entries['name'].set_text('Synthetic embedded supplier')
                self.click(editor.save)
                self.assertEqual('', editor.error.get_text())
                self.assertIn('Synthetic embedded supplier', [supplier.name for supplier in self.workflow.list_suppliers()])
            editor.window.destroy()

    def test_hidden_open_feedback_has_one_header_card_gap(self):
        from gtk_ui.form_style import content_card, show_error
        from gtk_ui.households.page import HouseholdPage
        from tests.gtk_form_style_conformance import settle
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

        from gi.repository import Gdk, Graphene

        from gtk_ui.styles import install_application_styles
        provider = install_application_styles(Gdk.Display.get_default())
        errors = []
        provider.connect('parsing-error', lambda _p, _section, error: errors.append(str(error)))
        self.assertEqual([], errors)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(self.workflow)))
        app.win = Gtk.Window(title='Fixture form matrix')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        def settle():
            for _ in range(55):
                self.drain()
                time.sleep(.005)
        def observe(window, name, size=None):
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
                xid = window_xid(window)
                options = ['-screen'] if name.startswith('meter-overflow-') else []
                subprocess.run(['import', *options, '-window', str(xid),
                                str(Path(capture) / (name + '.png'))], check=True)
                if name.startswith('tariff-preview'):
                    scroll = next(widget for widget in descendants(window)
                                  if isinstance(widget, Gtk.ScrolledWindow))
                    adjustment = scroll.get_vadjustment()
                    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                    settle()
                    subprocess.run(['import', '-window', str(xid), str(Path(capture) / (name + '-detail.png'))], check=True)
        for size in ((1024, 700), (1200, 800)):
            self.choose(app.household_selector.view.selector, self.b)
            self.click(app.sidebar['meters'])
            observe(app.win, f'household-metering-{size[0]}', size)
            sidebar = app.sidebar['dashboard'].get_parent()
            self.assertIsNone(sidebar.get_ancestor(Gtk.ScrolledWindow))
            previous_bottom = 0
            for control in (app.sidebar['dashboard'], app.sidebar['history'], app.sidebar['meters'], app.sidebar['services'],
                            app.sidebar['catalogue'], app.household_selector.view.widget, sidebar.get_last_child()):
                ok, point = control.compute_point(app.win, Graphene.Point())
                self.assertTrue(ok)
                self.assertGreaterEqual(point.y, previous_bottom)
                self.assertLessEqual(point.y + control.get_height(), app.win.get_height())
                previous_bottom = point.y + control.get_height()
            for control in (app.sidebar['dashboard'], app.sidebar['history'], app.sidebar['catalogue'], app.sidebar['meters'], app.sidebar['services']):
                icon = control.get_child().get_first_child()
                self.assertEqual(18, icon.get_pixel_size())
                self.assertTrue(icon.get_paintable().get_file().get_basename().endswith('-symbolic.svg'))
            self.assertTrue(app.sidebar['meters'].has_css_class('sidebar-button-active'))
            self.choose(app.household_selector.view.selector, self.a)
            for button, route in ((app.sidebar['meters'], 'meters'), (app.sidebar['services'], 'services'), (app.sidebar['catalogue'], 'catalogue')):
                self.click(button)
                self.assertEqual(route, app.stack.get_visible_child_name())
                observe(app.win, f'household-{route}-{size[0]}', size)
        self.choose(app.household_selector.view.selector, self.a)
        self.click(app.sidebar['services'])
        page = app.services
        service_id = self.services[self.a].service_id
        for key in ('new', 'supplier', 'supplier_account', 'account'):
            if key == 'supplier':
                self.click(page.controls['accounts'])
            editor = self.open(page, key)
            observe(editor.window, 'service-' + key)
            editor.window.destroy()
        account_id = self.accounts[self.a].account_id
        self.workflow.create_account(self.workflow.context, 'Резервний рахунок для спільного приміщення')
        self.store.create_service(
            self.a, 'water', 'Гаряча вода для спільного приміщення з додатковою назвою',
            '2026-02', account_id, self.plan.plan_id,
            bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        sizes = ((1024, 700), (1200, 800))
        with patch('gtk_ui.households.services.kyiv_clock', return_value=datetime(2026, 2, 21)):
            for size in sizes:
                self.click(app.sidebar['services'])
                observe(app.win, f'service-list-{size[0]}', size)
                self.click(page.controls['accounts'])
                observe(app.win, f'account-directory-{size[0]}', size)
                self.click(page.controls['back'])
                self.click(page.controls[service_id, 'open'])
                observe(app.win, f'service-detail-{size[0]}', size)
                history = self.open(page, (service_id, 'history'))
                observe(history.window, f'service-history-{size[0]}', (460 if size[0] == 1024 else 620, 500))
                history.window.close()
                editor = self.open(page, 'replace-account')
                self.choose(editor.choices['provider'], self.plan.supplier_id)
                self.submit_preview(editor, month='2026-03', title='Новий рахунок', number='00012')
                observe(editor.window, f'account-replacement-{size[0]}', (620 if size[0] == 1200 else 460, 700))
                editor.window.destroy()
                key = next(key for key in page.controls if isinstance(key, tuple)
                           and key[0] == 'account' and key[-1] == account_id)
                self.click(page.controls[key])
                observe(app.win, f'account-empty-{size[0]}', size)
        correction = self.open(app.accounts, 'correct')
        observe(correction.window, 'account-correction', (460, 600))
        correction.window.destroy()
        payment_editor = self.open(app.accounts, 'payment')
        self.click(payment_editor.save)
        observe(payment_editor.window, 'account-payment-feedback', (460, 500))
        self.submit(payment_editor, amount='25', month='2026-01', date='2026-02-21')
        payment = self.workflow.account_payments(self.workflow.context, account_id)[0]
        reversal = self.open(app.accounts, ('payment', payment.fact_id, 'reverse'))
        observe(reversal.window, 'account-reversal', (460, 500))
        self.submit(reversal, reason='Повторний запис')
        adjustment = self.open(app.accounts, 'adjustment')
        observe(adjustment.window, 'account-adjustment', (460, 500))
        self.submit(adjustment, amount='10', month='2026-01', reason='Звірка балансу')
        for size in sizes:
            self.choose(app.accounts.operation_filter, '')
            observe(app.win, f'account-populated-{size[0]}', size)
            self.choose(app.accounts.operation_filter, 'adjustment')
            observe(app.win, f'account-filtered-{size[0]}', size)
        for key in ((service_id, 'assignment'), (service_id, 'cease'), (service_id, 'resume'),
                    (service_id, 'defaults'), (service_id, 'history')):
            self.click(app.sidebar['services'])
            editor = self.open(page, key)
            observe(editor.window, 'service-' + key[1])
            editor.window.destroy()
        self.canonical_fixed_service()
        canonical, = self.workflow.list_service_tariff_plans()
        preview = self.workflow.preview_plan(self.workflow.plan_form(canonical.plan_id), (
            SharedRateEdit(canonical.components[0].key, '2027-01-01', Decimal('2.3450')),
        ))
        self.workflow.confirm_plan(preview, False)
        self.click(app.sidebar['catalogue'])
        app.catalogue.widget.set_current_page(2)
        tariff_page = app.catalogue.pages['tariffs']
        tariff_card = catalogue_card(tariff_page, canonical.name)
        _, history = next(catalogue_menu_items(tariff_card, 'Історія змін'))
        self.click(history)
        for size in sizes:
            observe(app.win, f'canonical-rate-history-{size[0]}', size)
        back, = catalogue_inline_buttons(tariff_page, '← Назад')
        self.click(back)
        tariffs = self.open_shared_plans(app)
        for size in sizes:
            observe(app.win, f'shared-rate-history-{size[0]}', size)
            editor = self.open(tariffs, self.plan.plan_id)
            observe(editor.window, f'shared-rate-editor-{size[0]}',
                    (460 if size[0] == 1024 else 620, 600))
            editor.window.close()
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
        self.click(app.sidebar['meters'])
        meters = app.meters.view
        context = self.workflow.context
        self.catalogue_meter_service('electricity')
        for size in sizes:
            modal_size = (460 if size[0] == 1024 else 620, 600)
            editor = self.open(meters, 'named')
            self.choose(editor.choices['service'], 'electricity')
            count = next(widget for widget in descendants(editor.box) if isinstance(widget, Gtk.SpinButton))
            count.set_value(2)
            self.fill(editor.entries['value', 0], '12')
            self.fill(editor.entries['value', 1], '45')
            editor.window.get_child().get_vadjustment().set_value(0)
            observe(editor.window, f'meter-add-{size[0]}', modal_size)
            adjustment = editor.window.get_child().get_vadjustment()
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            observe(editor.window, f'meter-add-zones-{size[0]}', modal_size)
            if size == sizes[-1]:
                self.submit(editor, name='Двозонний лічильник', month='2026-02', serial='EL-210',
                            installed='2026-02-04')
            else:
                editor.window.destroy()
        identity = next(item.installation_id for item in self.workflow.meter_installations(context)
                        if item.metadata.name == 'Двозонний лічильник')
        for size in sizes:
            modal_size = (460 if size[0] == 1024 else 620, 600)
            observe(app.win, f'meter-cards-installed-{size[0]}', size)
            menu = meters.controls[identity, 'history'].get_ancestor(Gtk.Popover)
            menu.get_parent().popup()
            observe(app.win, f'meter-overflow-{size[0]}', size)
            menu.popdown()
            for kind in ('history', 'edit', 'remove'):
                editor = self.open(meters, (identity, kind))
                observe(editor.window, f'meter-{kind}-{size[0]}', modal_size)
                editor.window.destroy()
        installation = next(item for item in self.workflow.meter_installations(context)
                            if item.installation_id == identity)
        first, second = (channel.channel_id for channel in installation.snapshot.stream.channels)
        removal = self.open(meters, (identity, 'remove'))
        self.fill(removal.entries[first], '120')
        self.fill(removal.entries['month'], '2026-02')
        self.fill(removal.entries['removed'], '2026-02-14')
        self.click(removal.save)
        self.assertIn('Вкажіть числові показники для всіх зон.', self.rendered(removal.error))
        self.assertEqual(('120', '', '2026-02', '2026-02-14'),
                         tuple(removal.entries[key].get_text() for key in (first, second, 'month', 'removed')))
        self.assertEqual(installation, next(item for item in self.workflow.meter_installations(context)
                                            if item.installation_id == identity))
        self.fill(removal.entries[second], '120')
        self.submit(removal)
        archived = next(item for item in self.workflow.meter_installations(context)
                        if item.installation_id == identity)
        self.assertFalse(archived.installed)
        self.assertEqual(1, meters.tabs.get_current_page())
        for size in sizes:
            observe(app.win, f'meter-cards-removed-{size[0]}', size)
            editor = self.open(meters, (identity, 'edit'))
            observe(editor.window, f'meter-archived-edit-{size[0]}', (460 if size[0] == 1024 else 620, 600))
            if size == sizes[-1]:
                self.assertNotIn(0, editor.entries)
                self.submit(editor, installed='2026-02-03', removed='2026-02-15')
            else:
                editor.window.destroy()
        reloaded = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        edited = next(item for item in reloaded.meter_installations(reloaded.context)
                      if item.installation_id == identity)
        self.assertEqual((), edited.metadata.zone_names)
        self.assertEqual('2026-02-03', str(edited.metadata.installed_on))
        self.assertEqual('2026-02-15', str(edited.metadata.removed_on))
        self.assertEqual(archived.history, edited.history)
        history = self.open(meters, (identity, 'history'))
        self.assertIn('Зона 1', self.rendered(history.box))
        history.window.destroy()
        self.click(app.sidebar['services'])
        service_id = self.services[self.workflow.context.household_id].service_id
        for size in sizes:
            binding = self.open(app.services, (service_id, 'binding'))
            self.submit(binding, month='2026-02')
            observe(binding.window, f'household-meter-binding-{size[0]}', (460 if size[0] == 1024 else 620, 600))
            binding.window.destroy()

    def test_catalogue_service_wraps_long_provider_choices(self):
        from tests.gtk_form_style_conformance import settle

        persisted = 'Постачальник' * 25
        draft = 'Підприємство' * 30
        self.store.create_supplier(persisted)
        app = self.build_test_shell()
        app.win.set_default_size(1024, 700)
        app.win.present()
        settle()
        self.click(app.sidebar['catalogue'])
        catalogue = app.catalogue
        editor = self.open_catalogue_editor(catalogue, catalogue.pages['services'], 'Додати послугу')
        settle()
        window = editor.window
        opening_width = window.get_width()
        self.assertLessEqual(opening_width, app.win.get_width() - 48)

        draft_caption, = [widget for widget in descendants(window)
                          if isinstance(widget, Gtk.Label) and widget.get_text() == 'Назва нового постачальника']
        self.fill(draft_caption.get_mnemonic_widget(), draft)
        self.click(self.catalogue_button(window, 'Додати'))
        settle()
        self.assertEqual(opening_width, window.get_width())
        for caption in (persisted, f'{draft} · новий'):
            choice, = [widget for widget in descendants(window)
                       if isinstance(widget, Gtk.Label) and widget.get_text() == caption]
            layout = choice.get_layout()
            self.assertGreater(layout.get_line_count(), 1)
            self.assertLessEqual(layout.get_pixel_size()[0], choice.get_width())

    def test_catalogue_provider_and_shared_actions_follow_workspace_context(self):
        with self.conn:
            self.conn.execute('DELETE FROM household_workspace_state')
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        app = self.build_test_shell()
        self.assert_single_catalogue_route(app)
        self.assertIsNone(self.workflow.context.household_id)
        self.click(app.sidebar['catalogue'])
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
        self.click(app.sidebar['catalogue'])
        card = catalogue_card(providers, provider.name)
        self.assertFalse(catalogue_inline_buttons(card, 'Редагувати назву'))
        self.assertEqual(1, len(list(catalogue_menu_items(card, 'Редагувати назву'))))
        first = self.open_catalogue_editor(catalogue, card, 'Редагувати назву')
        stale = self.open_catalogue_editor(catalogue, card, 'Редагувати назву')
        self.assertEqual(provider.name, first.text('name'))
        self.fill(first.entries['name'], '  ')
        self.click(first.save)
        self.assertIn('Вкажіть назву', first.error.get_text())
        self.assertEqual('  ', first.text('name'))
        self.assertFalse(catalogue_inline_buttons(tariff_page, 'Спільні тарифні плани'))
        self.choose(self.shell_selector(app), self.a)
        self.submit(first, name='Newer provider')
        self.fill(stale.entries['name'], '  Retained input  ')
        self.click(stale.save)
        self.assertIn('відкрийте форму знову', stale.error.get_text())
        self.assertEqual('  Retained input  ', stale.text('name'))
        stale.window.destroy()
        self.assertIn(replace(provider, name='Newer provider'), self.workflow.list_suppliers())

        self.click(app.sidebar['catalogue'])
        catalogue.widget.set_current_page(2)
        self.assertIn('Newer provider · Overlap service', self.rendered(tariff_page))
        self.assertEqual(1, self.rendered(tariff_page).count(shared.name))
        shared_page = self.open_shared_plans(app)
        self.assertNotIn(shared.name, self.rendered(shared_page.widget))
        self.assertIn('Тарифи > Спільні тарифні плани', self.rendered(shared_page.widget))
        self.click(self.catalogue_button(tariff_page, '← Назад'))
        row = catalogue_card(tariff_page, shared.name)
        (menu, copy), = catalogue_menu_items(row, 'Редагувати / копіювати')
        (history_menu, history), = catalogue_menu_items(row, 'Історія змін')
        separators = [widget for widget in descendants(menu.get_popover()) if isinstance(widget, Gtk.Separator)]
        self.assertEqual([history.get_prev_sibling()], separators)
        self.assertIs(history_menu, menu)
        self.assertIs(separators[0].get_prev_sibling(), copy)
        self.click(self.catalogue_button(row, 'Історія змін'))
        self.assertFalse(catalogue_inline_buttons(tariff_page, 'Редагувати / копіювати'))
        self.assertEqual(1, len(list(catalogue_menu_items(tariff_page, 'Редагувати / копіювати'))))
        overlap = self.open_catalogue_editor(catalogue, tariff_page, 'Редагувати / копіювати')
        self.assertEqual(shared.name + ' (копія)', overlap.text('name'))
        self.fill(overlap.entries['effective_date'], '2026-03-01')
        self.fill(overlap.entries['supply'], '8')
        self.click(self.catalogue_button(overlap.window, 'Попередній перегляд'))
        before = self.native_facts()
        self.choose(self.shell_selector(app), MANAGEMENT_CHOICE)
        self.click(self.catalogue_button(overlap.window, 'Лише зберегти ставки'))
        self.assertTrue(overlap.error.get_visible())
        self.assertEqual(before, self.native_facts())
        overlap.window.destroy()
        self.click(app.sidebar['catalogue'])
        self.assertFalse(list(catalogue_menu_items(tariff_page, 'Редагувати / копіювати')))
        catalogue.widget.set_current_page(1)
        create = self.open_catalogue_editor(catalogue, providers, 'Додати постачальника')
        self.submit(create, name='Management provider')
        self.assertIn('Management provider', self.rendered(providers))

    def test_provider_card_uses_catalogue_forms_with_legacy_tariff_data(self):
        provider = self.store.create_supplier('Tariff provider')
        self.store.create_service_type(ServiceType('tariff-type', 'Tariff type', 'volume'))
        self.store.create_provider_offering(ProviderOffering('tariff-offer', provider.supplier_id, 'tariff-type'))
        component = TariffComponentDefinition(
            'fee', 'Абонплата', ChargeKind.FIXED, '', None, (TariffRateDefinition('2026-01-01', Decimal('20')),)
        )
        self.store.create_utility_plan(TariffPlan('legacy-tariff', 'tariff-offer', 'Legacy tariff', (component,)))
        app = self.build_test_shell()
        self.click(app.sidebar['catalogue'])
        app.catalogue.widget.set_current_page(1)
        page = app.catalogue.pages['providers']
        card = catalogue_card(page, provider.name)
        self.assertIn('Тариф: Legacy tariff', self.rendered(card))
        self.assertFalse(self.catalogue_button(card, 'Додати тариф').get_sensitive())

        def field(editor, caption):
            return next(widget.get_mnemonic_widget() for widget in descendants(editor.window)
                        if isinstance(widget, Gtk.Label) and widget.get_text() == caption)

        service_editor = self.open_catalogue_editor(app.catalogue, card, 'Додати послугу')
        locked = field(service_editor, 'Постачальник')
        self.assertEqual(provider.supplier_id, locked.get_selected_key())
        self.assertFalse(locked.get_sensitive())
        self.submit(service_editor, title='Catalogue service')
        service = next(record for record in self.workflow.list_catalog_services() if record.title == 'Catalogue service')
        card = catalogue_card(page, provider.name)
        self.assertIn('Послуга: Catalogue service', self.rendered(card))

        tariff_editor = self.open_catalogue_editor(app.catalogue, card, 'Додати тариф')
        self.assertEqual(provider.supplier_id, field(tariff_editor, 'Постачальник').get_selected_key())
        self.choose(field(tariff_editor, 'Послуга'), service.catalog_service_id)
        self.fill(field(tariff_editor, 'Назва складової'), 'Абонплата')
        self.submit(tariff_editor, name='Catalogue tariff')
        tariff, = self.workflow.list_service_tariff_plans(provider.supplier_id)
        self.assertEqual(service.catalog_service_id, tariff.catalog_service_id)
        self.assertIsNone(tariff.components[0].rates[0].value)
        legacy, = self.workflow.list_utility_plans('tariff-offer')
        self.assertEqual('legacy-tariff', legacy.plan_id)

    def test_provider_card_distinguishes_tariff_from_service_with_the_same_name(self):
        title = 'Вивіз сміття'
        provider = self.store.create_supplier('Спецкомунтранс')
        self.store.create_service_type(ServiceType('waste-type', title, 'none'))
        self.store.create_provider_offering(ProviderOffering('waste-offering', provider.supplier_id, 'waste-type'))
        self.workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('waste', title)), (provider.supplier_id,), (),
        )
        component = TariffComponentDefinition(
            'fee', 'Абонплата', ChargeKind.FIXED, '', None, (TariffRateDefinition('2026-01-01', Decimal('20')),)
        )
        self.workflow.create_service_tariff_plan(
            ServiceTariffPlan('waste-tariff', provider.supplier_id, 'waste', title, (component,))
        )
        app = self.build_test_shell()
        self.click(app.sidebar['catalogue'])
        app.catalogue.widget.set_current_page(1)
        card = catalogue_card(app.catalogue.pages['providers'], provider.name)
        labels = [widget.get_text() for widget in descendants(card)
                  if isinstance(widget, Gtk.Label) and widget.get_parent() is card]
        self.assertCountEqual([f'Послуга: {title}', f'Тариф: {title}'], labels)
