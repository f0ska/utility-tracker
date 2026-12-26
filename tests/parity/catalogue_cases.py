"""Scenarios of the shared catalogue and guide, run through the controls of each desktop.

A harness supplies the controls named in household_screen_cases.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.catalogue_storage import CatalogServiceCommand
from composition import build_desktop_application
from core.service_catalogue import CatalogService


class CatalogueCases:
    def new_catalogue_service(self: Any, page, title, provider):
        editor = self.open(page, 'create')
        create = editor.save
        self.fill(editor.entries['title'], title)
        self.assertFalse(self.control_enabled(create))
        self.fill(editor.entries['new_provider'], provider)
        self.click(self.command(editor, 'Додати'))
        self.assertEqual('', editor.text('new_provider'))
        self.assertTrue(self.control_enabled(create))
        self.click(create)
        self.assertFalse(self.is_open(editor))

    def test_empty_catalogue_is_filled_up_to_a_connected_household_service(self: Any):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'empty.sqlite'
            SQLiteCatalogueInitialConfiguration(database).complete()
            workflow = build_desktop_application(database=database, clock=lambda: self.now).workflows
            shell = self.open_shell(workflow, database)
            shell.switch_tab('getting-started')
            guide = shell.guide_page
            self.click(guide.controls['household'])
            creation = shell.household_management.view.dialogs[-1]
            self.fill(creation.entries['name'], 'Квартира')
            self.click(creation.save)

            shell.switch_tab('getting-started')
            self.assertIn('Виконано 1 з 5', self.rendered(guide.widget))
            self.click(guide.controls['providers'])
            self.assertEqual('catalogue', shell.active_tab)
            services, providers, tariffs = (
                shell.catalogue.view.pages[key] for key in ('services', 'providers', 'tariffs')
            )
            self.assertIn('Послуг ще немає.', self.rendered(services.widget))
            self.assertIn('Додайте постачальника під час створення послуги.', self.rendered(providers.widget))
            self.assertFalse(self.control_enabled(tariffs.controls['create']))
            # Such a database has no built-in service types, so a shared plan could not be saved.
            self.assertNotIn('shared', tariffs.controls)
            self.new_catalogue_service(services, 'Вода', 'Водоканал')
            water, = workflow.list_catalog_services()
            provider, = workflow.list_suppliers()
            self.assertIn('Водоканал', self.rendered(services.widget))

            self.click(services.controls[water.catalog_service_id, 'tariff'])
            tariff = tariffs.dialogs[-1]
            self.assertEqual((water.catalog_service_id, provider.supplier_id),
                             (tariff.key('service'), tariff.key('provider')))
            self.click(tariff.save)
            self.assertEqual('Вкажіть назву тарифу.', self.error_text(tariff))
            self.fill(tariff.entries['name'], 'Водопостачання 2026')
            self.fill(tariff.entries['date'], '2026-01-01')
            self.choose(tariff.choices['kind', 0], 'metered')
            for key, value in (('title', 'Обсяг'), ('unit', 'м³'), ('role', 'Обсяг'), ('price', 'дорого')):
                self.fill(tariff.entries[key, 0], value)
            self.click(tariff.save)
            self.assertEqual('Вкажіть невід’ємну числову ціну.', self.error_text(tariff))
            self.fill(tariff.entries['price', 0], '30,5')
            self.click(tariff.save)
            self.assertFalse(self.is_open(tariff))
            plan, = workflow.list_service_tariff_plans()
            self.assertIn('30.5', self.rendered(tariffs.widget))

            shell.switch_tab('getting-started')
            self.click(guide.controls['meters'])
            meter = self.open(shell.meters.view, 'named')
            self.choose(meter.choices['service'], water.catalog_service_id)
            self.fill(meter.entries['name'], 'Водомір')
            self.fill(meter.entries['month'], '2026-02')
            self.fill(meter.entries['value', 0], '100')
            self.click(self.command(meter, 'Додати лічильник'))
            self.assertFalse(self.is_open(meter))
            context: Any = workflow.context
            installed, = workflow.meter_installations(context)

            personal = workflow.create_supplier_account(context, provider.supplier_id, '1')
            workflow.create_account(context, 'Вода', personal.supplier_account_id)
            shell.switch_tab('getting-started')
            self.click(guide.controls['services'])
            connection = self.open(shell.services.view, 'new')
            self.choose(connection.choices['service'], water.catalog_service_id)
            self.fill(connection.entries['month'], '2026-02')
            self.assertEqual(plan.plan_id, connection.selected('plan'))
            for key, choice in connection.choices.items():
                if isinstance(key, tuple):
                    self.choose(choice, (installed.installation_id,))
            self.click(connection.save)
            self.assertEqual('', self.error_text(connection) if self.is_open(connection) else '')
            self.assertEqual(['Вода'], [service.title for service in workflow.list_services()])

            shell.switch_tab('getting-started')
            shown = self.rendered(guide.widget)
            self.assertIn('Виконано 6 з 7', shown)
            self.assertEqual(1, shown.count('Ще не виконано'))
            self.click(guide.controls['providers'])
            self.assertIs(providers.widget, self.shown_catalogue_page(shell))

    def test_provider_rename_and_cutoff_explain_refusals(self: Any):
        workflow = self.workflow
        self.canonical_fixed_service()
        provider = next(row for row in workflow.list_suppliers() if row.name == 'Canonical provider')
        shell = self.open_shell(workflow)
        shell.switch_tab('catalogue')
        page = shell.catalogue.view.pages['providers']
        rename = self.open(page, (provider.supplier_id, 'rename'))
        self.fill(rename.entries['name'], ' ')
        self.click(rename.save)
        self.assertEqual('Вкажіть назву постачальника.', self.error_text(rename))
        self.fill(rename.entries['name'], 'Нова назва')
        workflow.rename_provider(provider.supplier_id, provider.name, 'Інша назва')
        self.click(rename.save)
        self.assertIn('змінилися', self.error_text(rename))
        self.assertEqual('Нова назва', rename.text('name'))
        rename.close()

        cutoff = self.open(page, (provider.supplier_id, 'cutoff'))
        check, confirm = (self.command(cutoff, caption) for caption in ('Перевірити', 'Підтвердити припинення'))
        self.assertFalse(self.control_enabled(confirm))
        for month in ('2026-13', ''):
            self.fill(cutoff.entries['cutoff'], month)
            self.click(check)
            self.assertIn('РРРР-ММ', self.error_text(cutoff))
        self.fill(cutoff.entries['cutoff'], '2026-05')
        self.click(check)
        self.assertIn('Canonical service · з 2026-05', self.rendered(cutoff.window))
        self.fill(cutoff.entries['cutoff'], '2026-06')
        self.assertFalse(self.control_enabled(confirm))
        self.click(check)
        self.click(confirm)
        self.assertFalse(self.is_open(cutoff))
        self.assertIn('припиняє роботу з 2026-06', self.rendered(page.widget))
        self.assertNotIn((provider.supplier_id, 'cutoff'), page.controls)

    def test_tariffs_are_filtered_and_repriced_from_a_date(self: Any):
        self.canonical_fixed_service()
        workflow = self.workflow
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (), ('Водоканал',),
        )
        plan = next(row for row in workflow.list_service_tariff_plans())
        shell = self.open_shell(workflow)
        shell.switch_tab('catalogue')
        page = shell.catalogue.view.pages['tariffs']
        self.assertIn('Активних: 0', self.rendered(page.widget))
        self.choose(page.filters['service'], 'water')
        self.assertIn('Активних: 1', self.rendered(page.widget))
        self.assertIn('Тарифів за цими фільтрами немає.', self.rendered(page.widget))
        self.click(self.find_button(page.widget, 'Скинути'))
        self.assertIn(plan.name, self.rendered(page.widget))
        prices = self.open(page, (plan.plan_id, 'prices'))
        self.fill(prices.entries['date'], '2026-03-01')
        key, = (key for key in prices.entries if key != 'date')
        self.fill(prices.entries[key], '-1')
        self.click(prices.save)
        self.assertEqual('Вкажіть невід’ємну числову ціну.', self.error_text(prices))
        self.fill(prices.entries[key], '7')
        self.click(prices.save)
        self.assertFalse(self.is_open(prices))
        self.click(page.controls[plan.plan_id, 'history'])
        history = self.rendered(page.widget)
        self.assertIn('2026-03-01', history)
        self.assertRegex(history, r'2026-03-01\s+7\s')
        self.click(page.controls['back'])
        self.assertIn('Фільтри', self.rendered(page.widget))
