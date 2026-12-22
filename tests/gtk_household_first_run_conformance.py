"""Native GTK household first-run scenarios."""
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
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gtk

from application.catalogue_storage import CatalogServiceCommand
from composition import (
    build_desktop_application,
)
from composition.gtk_application import UtilityTrackerApp
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.service_catalogue import (
    CatalogService,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from gtk_ui.form_style import FormFeedback
from tests.gtk_household_controls import (
    GtkHouseholdControls,
    catalogue_card,
    catalogue_inline_buttons,
    descendants,
)


class GtkHouseholdFirstRunTests(GtkHouseholdControls):
    def setUp(self):
        self.pages = []
        self.addCleanup(self.close_pages)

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
            with patch('gtk_ui.appearance.os.replace', side_effect=PermissionError):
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
            self.assertFalse(forbidden & {w.get_label() for w in descendants(provider_page)
                                          if isinstance(w, Gtk.Button)})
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
            self.assertFalse(catalogue_inline_buttons(tariff_page, 'Спільні тарифні плани'))
            card = catalogue_card(tariff_page, tariff.name)
            dated = self.open_catalogue_editor(catalogue, card, 'Змінити тариф')
            self.submit(dated, date='2026-03-01', monthly='255')
            saved, = workflows.list_service_tariff_plans()
            self.assertEqual(Decimal('255'), saved.components[0].rates[-1].value)

            self.exercise_catalogue_subscription_and_meter(app, database, provider.supplier_id, service.catalog_service_id)

    def test_first_household_from_empty_database_to_readings_and_payment(self):
        def inspect(window, state):
            if environ.get('GTK_FORM_RENDER_DIR'):
                from tests.gtk_surface_routes_conformance import capture_modal_widths

                capture_modal_widths(self, window, state)

        from gtk_ui.form_style import FormSection

        database = Path(self.enterContext(TemporaryDirectory())) / 'first-billing.sqlite'
        now = datetime(2026, 2, 21)
        month = '2026-02'
        self.assertFalse(database.exists())

        def build(*, database, clock):
            return build_desktop_application(database=database, clock=lambda: now)

        with (patch.object(UtilityTrackerApp, 'install_system_icon'),
              patch.object(UtilityTrackerApp, '_build_desktop', side_effect=build)):
            app = UtilityTrackerApp(database=database, standalone=True)
            app.set_application_id(f'{app.get_application_id()}.FirstBillingTest{uuid4().hex}')
            self.assertTrue(app.register(None))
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

        self.click(button(app.dashboard.widget, 'Створити оселю'))
        home_editor = dialog('Нова оселя')
        inspect(home_editor, 'first-household')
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
                ('Пік', 'МВт·год', '6.48'), ('День', 'МВт·год', '4.32'), ('Ніч', 'МВт·год', '2.16'),
            )),
            ('Інтернет', 'Інтернет-провайдер', 'Домашній інтернет', 'fixed', (
                ('Абонплата', '', '250.00'),
            )),
            ('Опалення', 'Теплопостачальник', None, 'monthly_amount', ()),
        )
        def progress_text(root):
            bar, = (item for item in descendants(root) if isinstance(item, Gtk.ProgressBar))
            return bar.get_text()

        self.assertEqual('Виконано 1 з 5', progress_text(app.dashboard.widget))
        self.click(button(app.dashboard.widget, 'Додати через каталог'))
        self.assertEqual('catalogue', app.stack.get_visible_child_name())
        self.assertEqual(0, app.catalogue.widget.get_current_page())
        catalogue_page = app.catalogue.pages['services']
        for title, provider, tariff, method, components in catalogue_cases:
            self.click(button(catalogue_page, 'Додати послугу'))
            service_dialog = dialog('Нова послуга')
            self.fill(field(service_dialog, 'Назва послуги'), title)
            self.fill(field(service_dialog, 'Назва нового постачальника'), provider)
            self.click(button(service_dialog, 'Додати'))
            save_dialog(service_dialog, 'Створити послугу')
            if tariff is not None:
                card = catalogue_card(catalogue_page, title)
                self.click(self.catalogue_button(card, 'Додати тариф'))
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
                        self.fill(field(row, 'Група лічильника'), str(index) if unit == 'м³' else '1')
                        purposes = {'День': '1', 'Ніч': '2', 'Пік': '3'}
                        self.fill(field(row, 'Номер зони'), '1' if unit == 'м³' else purposes[component])
                    self.fill(field(row, 'Ціна, грн за одиницю' if unit else 'Ціна, грн/місяць'), price)
                inspect(tariff_dialog, f'tariff-{method}')
                save_dialog(tariff_dialog, 'Створити тариф')
                app.catalogue.widget.set_current_page(0)
                self.drain()

        catalogue_ids = {service.title: service.catalog_service_id for service in workflow.list_catalog_services()}
        provider_ids = {provider.name: provider.supplier_id for provider in workflow.list_suppliers()}
        tariff_ids = {plan.name: plan.plan_id for plan in workflow.list_service_tariff_plans()}
        self.assertEqual({'Вода', 'Електрика', 'Інтернет', 'Опалення'}, set(catalogue_ids))
        self.assertEqual({case[1] for case in catalogue_cases}, set(provider_ids))
        self.assertEqual({'Вода за водомірами', 'Три зони', 'Домашній інтернет'}, set(tariff_ids))

        self.click(app.btn_guide)
        self.assertEqual('Виконано 3 з 5', progress_text(app.guide.widget))
        self.click(button(app.guide.widget, 'Постачальники'))
        self.assertEqual(1, app.catalogue.widget.get_current_page())
        self.click(app.btn_guide)
        self.click(button(app.guide.widget, 'Тарифи'))
        self.assertEqual(2, app.catalogue.widget.get_current_page())
        self.click(app.btn_guide)
        self.click(button(app.guide.widget, 'Послуги оселі'))
        self.assertEqual('services', app.stack.get_visible_child_name())
        accounts = app.services
        self.click(accounts.controls['accounts'])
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
            ('Тризонний лічильник', 'МВт·год', (('День', '300', '310'), ('Ніч', '400', '404'), ('Пік', '500', '503'))),
        )
        self.click(app.btn_guide)
        self.click(button(app.guide.widget, 'Лічильники'))
        self.assertEqual('meters', app.stack.get_visible_child_name())
        meters = app.meters
        sources = {}
        meter_ids = {}
        for name, unit, channels in registers:
            meter = self.open(meters, 'named')
            self.choose(meter.choices['service'], catalogue_ids['Вода' if unit == 'м³' else 'Електрика'])
            spin, = (widget for widget in descendants(meter.window) if isinstance(widget, Gtk.SpinButton))
            spin.set_value(len(channels))
            for index, (_, opening, _) in enumerate(channels):
                self.fill(meter.entries['value', index], opening)
            inspect(meter.window, f'install-{len(channels)}-zones')
            self.submit(meter, name=name, month=month)
            added = next(item for item in workflow.meter_installations(self.workspace(workflow))
                         if item.metadata.name == name)
            for (zone, _, _), channel in zip(channels, added.snapshot.stream.channels, strict=True):
                sources[zone] = (added.snapshot.stream.stream_id, channel.channel_id)
                meter_ids[zone] = added.installation_id

        duplicate_id = 'alternate-water'
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService(duplicate_id, 'Вода')), (provider_ids['Водоканал'],), (),
        )
        for identity, name, size in ((duplicate_id, 'Лічильник іншої послуги', 1),
                                     (catalogue_ids['Вода'], 'Двозонний лічильник', 2)):
            meter = self.open(meters, 'named')
            picker = meter.choices['service']
            self.choose(picker, identity)
            caption = picker.get_model().get_string(picker.get_selected())
            self.assertIn(caption, ('Вода №1', 'Вода №2'))
            other = catalogue_ids['Вода'] if identity == duplicate_id else duplicate_id
            self.choose(picker, other)
            self.assertNotEqual(caption, picker.get_model().get_string(picker.get_selected()))
            self.choose(picker, identity)
            spin, = (widget for widget in descendants(meter.window) if isinstance(widget, Gtk.SpinButton))
            spin.set_value(size)
            for index in range(size):
                self.fill(meter.entries['value', index], '100')
            inspect(meter.window, f'install-extra-{size}-zones')
            self.submit(meter, name=name, month=month)

        electricity = next(item for item in workflow.meter_installations(self.workspace(workflow))
                           if item.snapshot.stream.stream_id == sources['День'][0])
        edit = self.open(meters, (electricity.installation_id, 'edit'))
        inspect(edit.window, 'edit-three-zone-meter')
        self.fill(edit.entries['serial'], 'E-123')
        self.submit(edit)

        self.click(app.btn_services)
        for title, provider, tariff, method, components in reversed(catalogue_cases):
            connection = self.open(app.services, 'new')
            self.fill(connection.entries['month'], month)
            self.choose(connection.choices['service'], catalogue_ids[title])
            self.choose(connection.choices['provider'], provider_ids[provider])
            self.choose(connection.choices['method'], method)
            self.choose(connection.choices['account'], account_ids[f'Рахунок · {title}'])
            if tariff is not None:
                self.choose(connection.choices['plan'], tariff_ids[tariff])
            if method == 'metered':
                if title == 'Вода':
                    self.assertNotIn('Лічильник іншої послуги', self.rendered(connection.window))
                    self.assertNotIn('Двозонний лічильник', self.rendered(connection.window))
                metered = components if title == 'Вода' else components[:1]
                self.assertEqual(len(metered), sum(key[0] == 'source' for key in connection.choices if isinstance(key, tuple)))
                for index, (name_of_register, _, _) in enumerate(metered, 1):
                    self.choose(connection.choices['source', str(index)], (meter_ids[name_of_register],))
            if method != 'metered':
                self.assertFalse(any(isinstance(key, tuple) for key in connection.choices))
            inspect(connection.window, f'connect-{method}-{len(components)}-components')
            self.submit(connection)
            if method in ('monthly_amount', 'fixed'):
                self.click(app.btn_guide)
                expected = 'Виконано 4 з 5' if method == 'monthly_amount' else 'Виконано 5 з 6'
                self.assertEqual(expected, progress_text(app.guide.widget))
                self.click(app.btn_services)
        self.assertEqual(set(catalogue_ids), {service.title for service in workflow.list_services()})

        now = datetime(2026, 3, 21)
        self.click(app.btn_guide)
        self.assertEqual('Виконано 6 з 7', progress_text(app.guide.widget))
        self.click(button(app.guide.widget, 'Відкрити форму періоду'))
        readings = dialog('Зареєструвати показники')
        self.assertEqual(month, field(readings, 'Період (РРРР-ММ):').get_text())
        form = workflow.period_form(month, installation_labels=True)
        for name, unit, channels in registers:
            for zone, _, reading in channels:
                stream_id, channel_id = sources[zone]
                key = f'stream.{stream_id}.{month}.{channel_id}'
                expected = next(entry for group in form.groups for entry in group.fields if entry.key == key)
                if len(channels) == 1:
                    self.assertIn(name, expected.label)
                else:
                    self.assertEqual(zone, expected.label)
                self.fill(field(readings, f'{expected.label} ({unit}):'), reading)
        self.fill(field(readings, 'Сума від постачальника (грн):'), '410.75')
        inspect(readings, 'catalogue-monthly-readings')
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

        self.assertEqual('Виконано 7 з 7', progress_text(app.guide.widget))
        self.click(app.btn_dash)
        self.assertNotIn('Початок роботи', self.rendered(app.dashboard.widget))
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

        self.click(app.btn_guide)
        retained = button(app.guide.widget, 'Відкрити форму періоду')
        self.click(button(app.guide.widget, 'Керування оселями'))
        self.assertEqual('household-management', app.stack.get_visible_child_name())
        self.click(app.household_management.controls['new'])
        second_editor = dialog('Нова оселя')
        self.fill(field(second_editor, 'Назва оселі'), 'Друга оселя')
        save_dialog(second_editor, 'Додати оселю')
        second = next(row for row in workflow.list_households() if row.name == 'Друга оселя')
        self.choose(self.shell_selector(app), second.household_id)
        self.assertEqual('Виконано 3 з 5', progress_text(app.dashboard.widget))
        self.choose(self.shell_selector(app), home.household_id)
        with patch.object(app, 'show_error_dialog') as error:
            self.click(retained)
            error.assert_called_once()
        self.assertEqual('dashboard', app.stack.get_visible_child_name())

        self.click(app.btn_meters)
        meter_page = app.meters
        removal = self.open(meter_page, (meter_ids['Гаряча вода'], 'remove'))
        self.fill(removal.entries[sources['Гаряча вода'][1]], '999')
        self.submit(removal, month='2026-03')
        self.click(app.btn_guide)
        self.assertEqual('Виконано 6 з 7', progress_text(app.guide.widget))
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_layout_polish_conformance import (
                allocate_stack,
                capture,
                exact_stack_host,
            )

            exact_stack_host(app)
            for width in (450, 760):
                allocate_stack(self, app, width)
                capture(app.win, f'guide-meter-shortage-{width}')
        self.click(app.btn_meters)
        replacement = self.open(meter_page, 'named')
        self.choose(replacement.choices['service'], catalogue_ids['Вода'])
        self.fill(replacement.entries['value', 0], '0')
        self.submit(replacement, name='Запасний водомір', month='2026-03')
        self.click(app.btn_guide)
        self.assertEqual('Виконано 7 з 7', progress_text(app.guide.widget))

        with closing(connect(database)) as connection, connection:
            connection.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)',
                               (home.household_id, '2026-03'))
        restarted = UtilityTrackerApp(desktop=build_desktop_application(
            database=database, clock=lambda: datetime(2026, 3, 21)))
        restarted.win = Gtk.Window()
        self.addCleanup(restarted.win.destroy)
        restarted.build_ui()
        self.assertNotIn('Початок роботи', self.rendered(restarted.dashboard.widget))
        self.click(restarted.btn_guide)
        self.assertEqual('Виконано 7 з 7', progress_text(restarted.guide.widget))
        self.click(restarted.btn_dash)
        self.assertEqual('dashboard', restarted.stack.get_visible_child_name())

    def exercise_catalogue_subscription_and_meter(self, app, database, provider, internet_id):
        workflows = app.workflows
        context = self.workspace(workflows)
        alternate = workflows.create_provider('Інший постачальник').supplier_id
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (provider, alternate), (),
        )
        plan = ServiceTariffPlan(
            'water-tariff', provider, 'water', 'Вода за показниками',
            (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', '1:1',
                                       (TariffRateDefinition('2026-02-01', Decimal('2')),)),),
            (TariffMeasurementRole('1:1', 'Обсяг', 'м³'),),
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

        for opening in ('1', '10'):
            meter = open_editor(meters, 'named')
            self.choose(meter.choices['service'], 'water')
            self.fill(meter.entries['value', 0], opening)
            self.submit(meter, name='Водомір', serial='W-1', month='2026-02')
        installations = workflows.meter_installations(context)
        identities = [item.snapshot.stream.stream_id for item in installations]
        self.assertEqual(2, len(set(identities)))
        self.assertEqual({'Водомір'}, {item.metadata.name for item in installations})
        self.assertEqual((), workflows.list_services())

        def selected_caption(control):
            return control.get_model().get_string(control.get_selected())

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
        source_key = ('source', '1')
        self.fill(editor.entries['month'], '2026-02')
        self.assertFalse(editor.save.get_sensitive())
        self.assertEqual(before, facts())
        captions = []
        for installation in installations:
            self.choose(editor.choices[source_key], (installation.installation_id,))
            captions.append(selected_caption(editor.choices[source_key]))
        self.assertEqual(2, len(set(captions)))
        self.assertTrue(all('Водомір' in caption for caption in captions))
        self.choose(editor.choices['method'], 'fixed')
        self.assertFalse(editor.choices['plan'].set_selected_key(plan.plan_id))
        self.assertNotIn(source_key, editor.choices)
        self.choose(editor.choices['method'], 'metered')
        self.assertEqual('', editor.choices[source_key].get_selected_key())
        self.choose(editor.choices[source_key], (installations[1].installation_id,))
        self.fill(editor.entries['month'], '2026-13')
        alert, = [widget for widget in descendants(editor.window) if isinstance(widget, FormFeedback)
                  and widget.get_mapped() and widget.get_text().startswith('Вкажіть дійсний місяць')]
        self.assertTrue(alert.get_focusable())
        self.assertTrue(alert.get_wrap())
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, editor.window, 'connect-invalid-month')
        self.assertFalse(editor.save.get_sensitive())
        self.assertEqual(before, facts())
        self.fill(editor.entries['month'], '2026-03')
        self.assertFalse(alert.get_mapped())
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
        self.assertTrue(all(item.installed for item in workflows.meter_installations(context)))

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
        self.assertIn('Зона 1: 10', self.rendered(meters.widget))

        retained_meter = open_editor(meters, 'named')
        self.fill(retained_meter.entries['name'], 'Прострочений')
        self.fill(retained_meter.entries['value', 0], '4')
        self.fill(retained_meter.entries['month'], '2026-02')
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
