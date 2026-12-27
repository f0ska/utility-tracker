"""Scenarios of the shared household screens, run through the controls of each desktop.

Beside the controls of HouseholdCases a harness supplies open_shell(workflow, database=None),
command(editor, caption), dismiss(editor), error_text(owner), set_number(editor, key, value),
focused(control), is_open(editor), caption(command) and toggle(check).
"""
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.catalogue_storage import CatalogServiceCommand
from application.desktop.contract import BalanceAdjustmentKind
from application.household_storage import HouseholdStreamInput
from composition import build_desktop_application
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdError
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ProviderOffering,
    ServiceTariffPlan,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
)
from presentation.households.management import HouseholdManagementScreen
from presentation.households.meters import HouseholdMetersScreen
from presentation.households.selection import MANAGEMENT_CHOICE
from presentation.households.services import HouseholdServicesScreen
from tests.household_records import add_stream, payments, streams
from tests.legacy_services import (
    OfferedService,
    create_offered_plan,
    create_offered_service,
    create_provider_offering,
    create_service_type,
)
from tests.metering_store import MeterStore

ADD_HOUSEHOLD = 'Додати оселю'
ADD_METER = 'Додати лічильник'


class HouseholdScreenCases:
    def make_shared_page(self: Any, kind, workflow, view):
        """Return the view of one screen outside the main window."""
        def ignore(*_args) -> None:
            pass

        if kind == 'services':
            screen: Any = HouseholdServicesScreen(workflow, view, ignore, open_account=ignore)
        else:
            screen = (HouseholdManagementScreen if kind == 'management' else HouseholdMetersScreen)(
                workflow, view, ignore, open_final_period=ignore,
            )
        self.screens = {**getattr(self, 'screens', {}), view: screen}
        screen.refresh()
        return view

    def open_in_kyiv_month(self: Any, page, key, month: str):
        """Open a form while it is this month in Kyiv, whatever the clock of the computer says."""
        with patch('application.desktop.household_workflow.datetime') as clock:
            clock.now.side_effect = lambda _zone: datetime.fromisoformat(month + '-01')
            editor = self.open(page, key)
        self.assertEqual(month, editor.text('month'))
        return editor

    def refresh(self: Any, page):
        """Reload a page of make_shared_page after a change made behind it."""
        self.screens[page].refresh()

    def add_water_meter(self: Any, page, **values):
        editor = self.open(page, 'named')
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        return editor

    def catalogue_service(self: Any, workflow):
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (), ('Водоканал',),
        )

    def test_selector_lists_households_and_opens_management(self: Any):
        shell = self.open_shell(self.workflow)

        def selector():
            return shell.household_selector.view.selector

        self.assertEqual(('A', 'B', '', 'Керування оселями'), self.choice_labels(selector()))
        self.choose(selector(), self.b)
        self.assertEqual(self.b, self.workflow.context.household_id)
        self.assertEqual('dashboard', shell.active_tab)
        self.choose(selector(), MANAGEMENT_CHOICE)
        self.assertEqual('household-management', shell.active_tab)
        self.assertEqual(MANAGEMENT_CHOICE, selector().get_selected_key())
        with patch.object(self.workflow, 'select_household', side_effect=HouseholdError('Вибір відхилено')):
            self.choose(selector(), self.a)
        self.assertEqual('Вибір відхилено', self.error_text(shell.household_selector.view))
        self.assertEqual(MANAGEMENT_CHOICE, selector().get_selected_key())
        self.choose(selector(), self.a)
        self.assertEqual('dashboard', shell.active_tab)
        self.assertEqual(self.a, selector().get_selected_key())

    def test_household_is_created_archived_restored_and_deleted(self: Any):
        with TemporaryDirectory() as directory:
            database = Path(directory) / 'initialized.sqlite'
            SQLiteCatalogueInitialConfiguration(database).complete()
            workflow = build_desktop_application(database=database).workflows
            shell = self.open_shell(workflow)
            page = shell.household_management.view
            self.assertIsNone(shell.household_selector.view.selector)
            self.click(shell.household_selector.view.command)
            first = page.dialogs[-1]
            self.assertTrue(self.focused(first.entries['name']))
            self.fill(first.entries['address'], 'Вулиця 1')
            self.click(self.command(first, ADD_HOUSEHOLD))
            self.assertTrue(self.error_text(first))
            self.assertTrue(self.is_open(first))
            self.assertEqual('Вулиця 1', first.text('address'))
            self.fill(first.entries['name'], 'Перша')
            self.click(self.command(first, ADD_HOUSEHOLD))
            self.assertFalse(self.is_open(first))
            first_id, = (row.household_id for row in workflow.list_households())
            self.assertEqual(first_id, shell.household_selector.view.selector.get_selected_key())

            shell.switch_tab('household-management')
            second = self.open(page, 'new')
            self.fill(second.entries['name'], 'Друга')
            self.click(self.command(second, ADD_HOUSEHOLD))
            second_id, = (row.household_id for row in workflow.list_households() if row.household_id != first_id)
            archive = self.open(page, (second_id, 'archive'))
            self.assertIn('«Друга» зникне з перемикача осель', self.rendered(archive.window))
            self.click(self.command(archive, 'Архівувати'))
            self.assertEqual([first_id], [row.household_id for row in workflow.list_households()])
            self.assertNotIn('Друга', self.choice_labels(shell.household_selector.view.selector))
            self.assertIn('Архівна оселя', self.rendered(page.widget))
            self.assertNotIn((second_id, 'archive'), page.controls)
            self.click(page.controls[second_id, 'restore'])
            self.assertIn('Друга', self.choice_labels(shell.household_selector.view.selector))
            self.assertNotIn('Архівна оселя', self.rendered(page.widget))

            cancelled = self.open(page, (second_id, 'delete'))
            self.assertTrue(self.focused(self.command(cancelled, 'Закрити')))
            self.dismiss(cancelled)
            self.assertEqual(2, len(workflow.list_household_management()))
            self.click(self.command(self.open(page, (second_id, 'delete')), 'Видалити'))
            with closing(connect(database)) as reopened:
                self.assertEqual([('Перша',)], reopened.execute('SELECT name FROM metering_households').fetchall())

    def test_archive_leads_to_the_missing_final_readings(self: Any):
        service = self.services[self.a]
        self.now = datetime(2026, 3, 21)
        self.workflow.submit_activity(self.workflow.activity_form(service.service_id, '2026-03', active=False))
        self.now = datetime(2026, 4, 21)
        shell = self.open_shell(self.workflow)
        self.choose(shell.household_selector.view.selector, self.b)
        shell.switch_tab('household-management')
        page = shell.household_management.view
        archive = self.open(page, (self.a, 'archive'))
        self.click(self.command(archive, 'Архівувати'))
        self.assertIn('Завершіть облік за 2026-02', self.error_text(archive))
        self.click(self.command(archive, 'Відкрити показники за 2026-02'))
        self.assertFalse(self.is_open(archive))
        self.assertEqual(self.a, self.workflow.context.household_id)

        final = shell.meters.view.dialogs[-1]
        self.assertEqual('2026-02-28', final.text('closure_date'))
        confirm = self.command(final, 'Підтвердити завершення')
        self.assertFalse(self.control_enabled(confirm))
        self.fill(final.entries['closure_date'], '28.02.2026')
        self.click(self.command(final, 'Перевірити'))
        self.assertIn('РРРР-ММ-ДД', self.error_text(final))
        self.fill(final.entries['closure_date'], '2026-02-28')
        self.click(self.command(final, 'Перевірити'))
        self.assertEqual('', self.error_text(final))
        self.assertIn('Water', self.rendered(final.window))
        reading, = (key for key in final.entries if key != 'closure_date')
        self.fill(final.entries[reading], '12а')
        self.click(confirm)
        self.assertEqual('Вкажіть числові показники для всіх зон.', self.error_text(final))
        self.assertEqual('12а', final.text(reading))
        # Another date asks for another check and keeps the typed reading.
        self.fill(final.entries['closure_date'], '2026-02-27')
        self.assertFalse(self.control_enabled(confirm))
        self.assertEqual({'closure_date'}, set(final.entries))
        self.click(self.command(final, 'Перевірити'))
        self.assertEqual('12а', final.text(reading))
        self.fill(final.entries[reading], '120')
        self.click(confirm)
        self.assertFalse(self.is_open(final))
        stream = next(row for row in streams(self.workflow) if row.stream.stream_id == 'a')
        self.assertEqual(self.values('120'), stream.episodes[-1].closing_values)

        self.choose(shell.household_selector.view.selector, self.b)
        shell.switch_tab('household-management')
        self.click(self.command(self.open(page, (self.a, 'archive')), 'Архівувати'))
        self.assertNotIn('A', self.choice_labels(shell.household_selector.view.selector))

    def test_meter_with_zones_is_added_edited_read_and_removed(self: Any):
        self.catalogue_service(self.workflow)
        page = self.make_shared_page('meters', self.workflow, self.new_view())
        self.pages.append(page)
        editor = self.add_water_meter(page, name='Двозонний', installed='2026-02-03', month='2026-02')
        self.fill(editor.entries['value', 0], '7')
        self.set_number(editor, 'zones', 2)
        self.assertEqual('7', editor.text(('value', 0)))
        self.fill(editor.entries['value', 1], 'вісім')
        self.click(self.command(editor, ADD_METER))
        self.assertEqual('Вкажіть числові показники для всіх зон.', self.error_text(editor))
        self.assertEqual('вісім', editor.text(('value', 1)))
        self.fill(editor.entries['value', 1], '8')
        self.click(self.command(editor, ADD_METER))
        self.assertFalse(self.is_open(editor))
        meter, = (item for item in self.workflow.meter_installations(self.workflow.context)
                  if item.metadata.name == 'Двозонний')
        self.assertEqual(date(2026, 2, 3), meter.metadata.installed_on)
        text = self.rendered(page.widget)
        for shown in ('Двозонний', 'Встановлено: 03.02.2026', 'Показники за 2026-02', 'Зона 1: 7', 'Зона 2: 8'):
            self.assertIn(shown, text)

        edit = self.open(page, (meter.installation_id, 'edit'))
        self.fill(edit.entries['serial'], 'A-12')
        self.click(self.command(edit, 'Зберегти'))
        self.assertIn('Серійний номер: A-12', self.rendered(page.widget))
        removal = self.open(page, (meter.installation_id, 'remove'))
        self.fill(removal.entries['month'], '2026-02')
        for channel, value in (('1', '17'), ('2', '18')):
            self.fill(removal.entries[channel], value)
        self.click(self.command(removal, 'Зняти лічильник'))
        self.assertEqual(1, self.selected_tab(page))
        self.assertNotIn((meter.installation_id, 'remove'), page.controls)
        history = self.rendered(self.open(page, (meter.installation_id, 'history')).window)
        for shown in ('Місяць', 'Показники', 'Зона 1', 'Зона 2', 'Початкові', 'Кінцеві', '7', '18'):
            self.assertIn(shown, history)
        self.assertIn('removed', self.open(page, (meter.installation_id, 'edit')).entries)

    def test_page_reports_that_a_paused_meter_waits_for_its_service(self: Any):
        meter, = self.workflow.meter_installations(self.workflow.context)
        self.now = datetime(2026, 3, 21)
        form = self.workflow.terminal_form(self.services[self.a].service_id, date(2026, 2, 28), resource_stop=True)
        self.workflow.submit_terminal(form, tuple(
            HouseholdStreamInput(source, endpoint.episode_id, self.values('115'))
            for source, endpoint in form.preparation.endpoints
        ))
        page = self.make_shared_page('meters', self.workflow, self.new_view())
        self.pages.append(page)
        for _ in range(2):
            self.click(page.controls[meter.installation_id, 'opening'])
            self.assertEqual('Облік за лічильником призупинено. Відновіть послугу.', self.error_text(page))
        self.open(page, (meter.installation_id, 'history'))
        self.assertEqual('', self.error_text(page))

    def test_meters_state_what_is_missing(self: Any):
        page = self.make_shared_page('meters', self.workflow, self.new_view())
        self.pages.append(page)
        self.assertIn('Знятих лічильників немає', self.rendered(page.widget))
        editor = self.open(page, 'named')
        self.assertIn('Додайте активну послугу в каталозі', self.rendered(editor.window))
        self.assertIn('Немає доступних варіантів: послуга', self.rendered(editor.window))
        self.assertFalse(self.control_enabled(self.command(editor, ADD_METER)))

    # Services and accounts

    def open_services(self: Any):
        shell = self.open_shell(self.workflow)
        shell.switch_tab('services')
        return shell, shell.services.view

    def water_providers(self: Any):
        """Offer one metered service from two providers that share the household meter."""
        workflow, context = self.workflow, self.workflow.context
        old, new = (workflow.create_provider(name).supplier_id for name in ('Старий постачальник', 'Новий постачальник'))
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(CatalogService('water-2', 'Вода')), (old, new), ())
        accounts = {}
        for provider, plan in ((old, 'old'), (new, 'new')):
            workflow.create_service_tariff_plan(ServiceTariffPlan(
                plan, provider, 'water-2', f'Тариф {plan}',
                (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', '1:1',
                                           (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
                (TariffMeasurementRole('1:1', 'Обсяг', 'м³'),),
            ))
            personal = workflow.create_supplier_account(context, provider, f'{plan}-1')
            accounts[provider] = workflow.create_account(context, f'Рахунок {plan}', personal.supplier_account_id).account_id
        return old, new, accounts

    def test_service_is_connected_with_a_new_meter_and_handed_to_another_provider(self: Any):
        workflow = self.workflow
        old, new, accounts = self.water_providers()
        shell, page = self.open_services()
        connection = self.open_in_kyiv_month(page, 'new', '2026-03')
        self.choose(connection.choices['service'], 'water-2')
        self.choose(connection.choices['provider'], old)
        self.fill(connection.entries['month'], '2026-13')
        self.assertIn('Вкажіть дійсний місяць', self.rendered(connection.window))
        self.assertFalse(self.control_enabled(connection.save))
        self.fill(connection.entries['month'], '2026-02')
        self.assertEqual('old', connection.selected('plan'))
        self.assertFalse(self.control_enabled(connection.save))
        self.click(self.command(connection, 'Встановити лічильник'))
        meter = page.dialogs[-1]
        self.fill(meter.entries['name'], 'Новий водомір')
        self.fill(meter.entries['value', 0], '100')
        self.click(self.command(meter, ADD_METER))
        self.assertFalse(self.is_open(meter))
        self.assertTrue(self.is_open(connection))

        def choose_meter(form):
            key, = (key for key in form.choices if isinstance(key, tuple))
            choice = form.choices[key]
            self.assertEqual(['Оберіть лічильник', 'Новий водомір'], list(self.choice_labels(choice)))
            meter_id, = (row.installation_id for row in workflow.meter_installations(workflow.context)
                         if row.metadata.name == 'Новий водомір')
            self.choose(choice, (meter_id,))

        choose_meter(connection)
        # Another selection in the meantime makes the filled form stale without losing it.
        selector = shell.household_selector.view.selector
        self.choose(selector, self.b)
        self.click(connection.save)
        self.assertIn('Робочий простір змінився', self.error_text(connection))
        self.assertEqual('old', connection.selected('plan'))
        connection.close()
        self.choose(shell.household_selector.view.selector, self.a)
        shell.switch_tab('services')
        connection = self.open(page, 'new')
        self.choose(connection.choices['service'], 'water-2')
        self.choose(connection.choices['provider'], old)
        self.fill(connection.entries['month'], '2026-02')
        choose_meter(connection)
        self.click(connection.save)
        self.assertFalse(self.is_open(connection))
        service, = (row for row in workflow.list_services() if row.catalog_service_id == 'water-2')
        self.assertIn('Вода', self.rendered(page.widget))

        transfer = self.open(page, (service.service_id, 'switch'))
        self.choose(transfer.choices['provider'], new)
        self.fill(transfer.entries['month'], '2026-02')
        choose_meter(transfer)
        self.fill(transfer.entries['switch_date'], '15.02.2026')
        self.click(transfer.save)
        self.assertIn('РРРР-ММ-ДД', self.error_text(transfer))
        self.fill(transfer.entries['switch_date'], '2026-02-15')
        self.click(transfer.save)
        handoff = page.dialogs[-1]
        self.assertIsNot(transfer, handoff)
        self.assertIn('З 2026-02-15 · ', self.rendered(handoff.window))
        reading, = handoff.entries.values()
        self.fill(reading, '-1')
        self.click(self.command(handoff, 'Підтвердити передачу'))
        self.assertEqual('Вкажіть невід’ємні показники для всіх зон.', self.error_text(handoff))
        self.click(self.command(handoff, 'Назад'))
        self.assertTrue(self.is_open(transfer))
        self.click(transfer.save)
        handoff = page.dialogs[-1]
        reading, = handoff.entries.values()
        self.fill(reading, '120')
        self.click(self.command(handoff, 'Підтвердити передачу'))
        self.assertFalse(self.is_open(handoff))
        self.assertFalse(self.is_open(transfer))
        successor = shell.services.service_id
        self.assertNotEqual(service.service_id, successor)
        self.assertEqual(accounts[new], workflow.resolve_service(successor, '2026-02').assignment.account_id)

    def test_accounts_are_created_reviewed_and_corrected(self: Any):
        workflow, account_id = self.workflow, self.accounts[self.a].account_id
        shell, page = self.open_services()
        self.click(page.controls['accounts'])
        supplier = self.open(page, 'supplier')
        self.click(supplier.save)
        self.assertEqual('Заповніть усі обов’язкові поля.', self.error_text(supplier))
        self.submit(supplier, name='Новий постачальник')
        supplier_id = next(row.supplier_id for row in workflow.list_suppliers() if row.name == 'Новий постачальник')
        personal = self.open(page, 'supplier_account')
        self.choose(personal.choices['supplier'], supplier_id)
        self.submit(personal, number='999')
        personal_id = next(row.supplier_account_id for row in workflow.list_supplier_accounts() if row.account_number == '999')
        created = self.open(page, 'account')
        self.choose(created.choices['supplier_account'], personal_id)
        self.submit(created, title='Новий рахунок')
        self.assertIn('Новий рахунок', self.rendered(page.widget))

        self.click(page.controls[account_id])
        self.assertEqual('service-account', shell.active_tab)
        account = shell.accounts.view
        payment = self.open(account, 'payment')
        self.fill(payment.entries['date'], '21.02.2026')
        self.fill(payment.entries['amount'], '50')
        self.click(payment.save)
        self.assertEqual('Введіть дату платежу у форматі РРРР-ММ-ДД', self.error_text(payment))
        self.assertTrue(self.focused(payment.entries['date']))
        self.submit(payment, date='2026-02-21', month='2026-01')
        self.assertEqual(Decimal('-73'), workflow.account_settlement(account_id).balance)
        fact, = payments(workflow, account_id)
        self.assertIn('Борг 73.00 грн', self.rendered(account.widget))
        self.choose(account.filters['operation'], 'adjustment')
        self.assertIn('За цими фільтрами операцій немає', self.rendered(account.widget))
        self.choose(account.filters['operation'], 'payment')
        reversal = self.open(account, ('payment', fact.fact_id, 'reverse'))
        self.click(reversal.save)
        self.assertIn('Вкажіть причину скасування', self.error_text(reversal))
        self.submit(reversal, reason='Повторний платіж')
        self.assertEqual(Decimal('-123'), workflow.account_settlement(account_id).balance)
        self.assertEqual('payment', account.filters['operation'].get_selected_key())
        self.assertNotIn(('payment', fact.fact_id, 'reverse'), account.controls)
        details = self.rendered(self.open(account, ('payment', fact.fact_id, 'details')).window)
        for text in ('Операція', 'Оплата', 'Розрахунковий період', '2026-01', 'Причина скасування', 'Повторний платіж'):
            self.assertIn(text, details.splitlines())
        adjustment = self.open(account, 'adjustment')
        self.choose(adjustment.choices['direction'], BalanceAdjustmentKind.CREDIT.value)
        self.submit(adjustment, amount='10', month='2026-01', reason='Перерахунок')
        self.assertEqual(Decimal('-113'), workflow.account_settlement(account_id).balance)
        correction = self.open(account, 'correct')
        self.fill(correction.entries['title'], ' ')
        self.click(correction.save)
        self.assertTrue(self.error_text(correction))
        self.submit(correction, title='Виправлений рахунок')
        self.assertIn('Виправлений рахунок', self.rendered(account.widget))
        self.click(account.controls['back'])
        self.assertEqual('services', shell.active_tab)
        self.assertIn('Виправлений рахунок', self.rendered(page.widget))

    def test_payment_account_replacement_is_previewed_first(self: Any):
        workflow, service = self.workflow, self.services[self.a]
        other = workflow.create_provider('Інший постачальник').supplier_id
        self.now = datetime(2026, 3, 21)
        _, page = self.open_services()
        self.click(page.controls[service.service_id, 'open'])
        replacement = self.open(page, 'replace-account')
        preview = self.command(replacement, 'Переглянути зміну')
        self.assertFalse(self.control_enabled(replacement.save))
        provider = self.plan.supplier_id
        saved = 'Ця зміна зачіпає збережені нарахування. Оберіть інший місяць.'
        incomplete = 'Вкажіть і постачальника, і номер особового рахунку або залиште обидва поля порожніми.'
        for month, title, supplier, number, text in (
            ('2026-04', '', '', '', 'Заповніть усі обов’язкові поля.'),
            ('2026-04', 'Новий рахунок', '', '224', incomplete),
            ('2026-04', 'Новий рахунок', provider, '', incomplete),
            ('2026-04', 'Новий рахунок', other, '224', 'Тариф і платіжний рахунок належать різним постачальникам.'),
            ('2026-13', 'Новий рахунок', provider, '224', 'Вкажіть дійсний календарний місяць у форматі РРРР-ММ.'),
            ('2025-12', 'Новий рахунок', provider, '224',
             'На вказаний місяць послугу ще не налаштовано. Оберіть інший місяць.'),
            ('2026-01', 'Новий рахунок', provider, '224', saved),
        ):
            with self.subTest(month=month, title=title, supplier=supplier, number=number):
                self.refuse_account(replacement, text, month=month, title=title, provider=supplier, number=number)
        self.choose(replacement.choices['target'], self.accounts[self.a].account_id)
        self.click(preview)
        self.assertEqual('Послуга вже використовує цей рахунок. Оберіть інший.', self.error_text(replacement))
        self.choose(replacement.choices['target'], '')
        self.fill(replacement.entries['month'], '2026-04')
        self.click(preview)
        self.assertEqual('', self.error_text(replacement))
        self.assertIn('З 2026-04', self.rendered(replacement.window))
        self.fill(replacement.entries['title'], 'Рахунок оселі')
        self.assertFalse(self.control_enabled(replacement.save))
        self.click(preview)
        self.click(replacement.save)
        self.assertFalse(self.is_open(replacement))
        accounts = {row.account_id: row.title for row in workflow.list_accounts()}
        self.assertEqual(['Рахунок оселі', accounts[self.accounts[self.a].account_id]], [
            accounts[workflow.resolve_service(service.service_id, month).assignment.account_id]
            for month in ('2026-04', '2026-03')
        ])

    def refuse_account(self: Any, replacement, text, *, provider, **values):
        for key, value in values.items():
            self.fill(replacement.entries[key], value)
        self.choose(replacement.choices['provider'], provider)
        self.click(self.command(replacement, 'Переглянути зміну'))
        self.assertEqual(text, self.error_text(replacement))
        self.assertFalse(self.control_enabled(replacement.save))

    def test_account_of_an_agreement_or_catalogue_service_keeps_its_provider(self: Any):
        workflow, store = self.workflow, self.store
        context = workflow.context
        provider, other = (workflow.create_provider(name).supplier_id for name in ('Перший', 'Інший'))
        create_service_type(store, ServiceType('waste-type', 'Відходи', 'none'))
        create_provider_offering(store, ProviderOffering('waste-offer', provider, 'waste-type'))
        fee = TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED, '', None,
                                        (TariffRateDefinition('2026-01-01', Decimal('2')),))
        create_offered_plan(store, TariffPlan('waste-plan', 'waste-offer', 'Відходи', (fee,)))
        number = workflow.create_supplier_account(context, provider, '11')
        account = workflow.create_account(context, 'Рахунок', number.supplier_account_id)
        agreement = create_offered_service(store, OfferedService(
            self.a, 'waste-type', 'waste-offer', 'waste-plan', account.account_id, '2026-02', 'Відходи'))
        foreign = workflow.create_account(
            context, 'Чужий', workflow.create_supplier_account(context, other, '12').supplier_account_id)
        catalogued = self.canonical_fixed_service()
        self.now = datetime(2026, 3, 21)
        text = 'Особовий рахунок належить іншому постачальнику. Оберіть інший рахунок.'
        for service in (agreement, catalogued):
            with self.subTest(service=service.title):
                _, page = self.open_services()
                self.click(page.controls[service.service_id, 'open'])
                replacement = self.open(page, 'replace-account')
                self.refuse_account(replacement, text, provider=other, month='2026-04', title='Новий', number='13')
                self.choose(replacement.choices['target'], foreign.account_id)
                self.click(self.command(replacement, 'Переглянути зміну'))
                self.assertEqual(text, self.error_text(replacement))

    def test_preset_service_is_reassigned_and_bound_to_another_meter(self: Any):
        from core.metering import MeasurementChannel

        workflow, service = self.workflow, self.services[self.a]
        spare = add_stream(workflow, (MeasurementChannel('main', 'main', 'м³'),))
        MeterStore(self.store.connection_factory).install(spare.stream.stream_id, 'spare', '2026-02', self.values('7'), expected_revision=spare.revision)
        plan = workflow.create_plan(workflow.context, 'water', 'Незалежний тариф')
        page = self.make_shared_page('services', workflow, self.new_view())
        self.pages.append(page)
        self.assertNotIn((service.service_id, 'defaults'), page.controls)
        binding = self.open(page, (service.service_id, 'binding'))
        self.fill(binding.entries['month'], '2025-12')
        self.click(self.command(binding, 'Завантажити місяць'))
        self.assertEqual('На вказаний місяць послугу ще не налаштовано. Оберіть інший місяць.', self.error_text(binding))
        self.fill(binding.entries['month'], '2026-02')
        self.click(self.command(binding, 'Завантажити місяць'))
        self.assertEqual({False, True}, {binding.checked(key) for key in binding.checks})
        for control in binding.checks.values():
            self.toggle(control)
        self.submit(binding)
        bound = workflow.resolve_service(service.service_id, '2026-02').measurement_bindings
        self.assertEqual({spare.stream.stream_id}, {source.stream_id for row in bound for source in row.sources})

        self.now = datetime(2026, 3, 21)
        assignment = self.open_in_kyiv_month(page, (service.service_id, 'assignment'), '2026-03')
        self.submit(assignment)
        self.choose(assignment.choices['plan'], plan.plan_id)
        self.submit(assignment)
        self.assertEqual(plan.plan_id, workflow.resolve_service(service.service_id, '2026-03').assignment.plan_id)
        history = self.rendered(self.open(page, (service.service_id, 'history')).window)
        for shown in ('З місяця', 'Платіжний рахунок', 'Незалежний тариф', 'Активна'):
            self.assertIn(shown, history)

    def test_dashboard_notice_leads_to_the_transfer_and_the_end_of_the_service(self: Any):
        service = self.canonical_fixed_service()
        provider = next(row for row in self.workflow.list_suppliers() if row.name == 'Canonical provider')
        self.workflow.commit_provider_cutoff(self.workflow.prepare_provider_cutoff(
            ProviderCutoff(provider.supplier_id, 'canonical', '2026-03')))
        self.now = datetime(2026, 3, 21)
        shell = self.open_shell(self.workflow)
        dashboard = shell.dashboard.widget
        self.assertIn('«Canonical service» · Canonical provider · припинення з 2026-03', self.rendered(dashboard))
        self.click(self.find_button(dashboard, 'Змінити постачальника'))
        self.assertEqual('dashboard', shell.active_tab)
        transfer = shell.services.view.dialogs[-1]
        self.assertEqual('2026-03', transfer.text('month'))
        transfer.close()
        self.click(self.find_button(dashboard, 'Припинити послугу'))
        end = shell.services.view.dialogs[-1]
        self.assertEqual('2026-03', end.text('month'))
        self.click(self.command(end, 'Перевірити'))
        self.click(end.save)
        self.assertFalse(self.workflow.resolve_service(service.service_id, '2026-03').activity.active)
        shell.switch_tab('dashboard')
        self.assertNotIn('припинення з 2026-03', self.rendered(dashboard))

    def test_retained_configuration_and_meter_forms_reject_selection_change(self: Any):
        self.catalogue_service(self.workflow)
        service = self.services[self.a]
        page, meters = (self.make_shared_page(kind, self.workflow, self.new_view()) for kind in ('services', 'meters'))
        self.pages.extend((page, meters))
        binding = self.open(page, (service.service_id, 'binding'))
        self.submit(binding, month='2026-02')
        addition = self.open(meters, 'named')
        self.workflow.select_household(self.b)
        for editor in (binding, addition):
            self.click(editor.save)
            self.assertIn('Робочий простір змінився', self.error_text(editor))
            self.assertTrue(self.is_open(editor))

    def test_resumption_restores_opening_after_contiguous_draft(self: Any):
        service_id = self.services[self.a].service_id
        self.now = datetime(2026, 3, 21)
        page = self.make_shared_page('services', self.workflow, self.new_view())
        self.pages.append(page)
        self.end_service(page, service_id, '2026-02')

        self.now = datetime(2026, 4, 21)
        before = self.native_facts()
        resume = self.open(page, (service_id, 'resume'))
        opening = ('a', 'main')
        self.submit(resume, month='2026-04')
        self.fill(resume.entries[opening], '5')
        for month in ('2026-03', '2026-04'):
            self.fill(resume.entries['month'], month)
            self.click(self.command(resume, 'Підготувати початкові показники'))
            self.assertEqual('', self.error_text(resume))
            self.assertEqual({'month', opening} if month == '2026-04' else {'month'}, set(resume.entries))
        self.assertEqual(before, self.native_facts())
        self.assertEqual('5', resume.text(opening))

        self.submit(resume)
        snapshot = next(s for s in streams(self.workflow) if s.stream.stream_id == 'a')
        self.assertEqual('2026-04', snapshot.episodes[-1].opening.month)
        self.assertEqual(self.values('5'), snapshot.episodes[-1].opening_values)
        meters = self.make_shared_page('meters', self.workflow, self.new_view())
        self.pages.append(meters)
        item, = self.workflow.meter_installations(self.workflow.context)
        self.assertTrue(item.installed)
        history = self.rendered(self.open(meters, (item.installation_id, 'history')).window)
        self.assertIn('2026-04', history)
        self.assertIn('2026-01', history)

    def test_preset_resumption_explains_migration_cutover(self: Any):
        self.conn.execute(
            "INSERT INTO household_migration_runs VALUES ('calendar-test','source','mapping','2026-02',1,'{}',0)",
        )
        self.conn.execute(
            "INSERT INTO household_migration_households VALUES ('calendar-test',?,'2026-02')", (self.a,),
        )
        self.conn.execute("UPDATE household_migration_runs SET completed=1 WHERE migration_id='calendar-test'")
        self.conn.commit()
        before = self.native_facts()
        page = self.make_shared_page('services', self.workflow, self.new_view())
        self.pages.append(page)
        editor = self.open(page, (self.services[self.a].service_id, 'resume'))
        self.fill(editor.entries['month'], '2026-01')
        self.click(editor.save)
        self.assertIn('перенесенню даних', self.error_text(editor))
        self.assertEqual(before, self.native_facts())

    def test_canonical_cessation_confirms_exact_cutoff_and_future_resumption(self: Any):
        service = self.canonical_fixed_service()
        workflow = self.workflow
        ceased = self.store.set_activity(self.a, service.service_id, '2026-06', False,
                                         expected_revision=service.revision)
        resumed = self.store.set_activity(self.a, service.service_id, '2026-06', True,
                                          expected_revision=ceased.revision)
        self.now = datetime(2026, 4, 21)
        shell, page = self.open_services()
        self.click(page.controls[service.service_id, 'open'])
        row = (service.service_id, 'cease')
        self.assertEqual('Припинити послугу', self.caption(page.controls[row]))
        self.assertIn((service.service_id, 'resume'), page.controls)
        before = self.native_facts()
        cancelled = self.open(page, row)
        preview = self.command(cancelled, 'Перевірити')
        for bad_month, message in (('2026-13', 'РРРР-ММ'), ('2026-01', 'ще не налаштовано')):
            with self.subTest(month=bad_month):
                self.fill(cancelled.entries['month'], bad_month)
                self.click(preview)
                self.assertIn(message, self.error_text(cancelled))
                self.assertFalse(self.control_enabled(cancelled.save))
        self.fill(cancelled.entries['month'], '2026-03')
        self.click(preview)
        self.assertIn('«Canonical service» неактивна з 2026-03', self.rendered(cancelled.window))
        self.assertIn('Заплановане відновлення з 2026-06', self.rendered(cancelled.window))
        self.assertNotIn('Закрити', self.rendered(cancelled.window))
        cancelled.close()
        self.assertFalse(self.is_open(cancelled))
        self.assertEqual(before, self.native_facts())

        stale = self.open(page, row)
        preview = self.command(stale, 'Перевірити')
        self.fill(stale.entries['month'], '2026-03')
        self.click(preview)
        self.assertTrue(self.control_enabled(stale.save))
        self.fill(stale.entries['month'], '2026-04')
        self.assertFalse(self.control_enabled(stale.save))
        self.assertNotIn('неактивна з 2026-03', self.rendered(stale.window))
        self.click(preview)
        self.assertIn('неактивна з 2026-04', self.rendered(stale.window))
        self.choose(shell.household_selector.view.selector, self.b)
        self.click(stale.save)
        self.assertIn('Робочий простір змінився', self.error_text(stale))
        self.assertEqual('2026-04', stale.text('month'))
        self.assertEqual(before, self.native_facts())
        stale.close()
        self.choose(shell.household_selector.view.selector, self.a)

        revised = self.open(page, row)
        self.fill(revised.entries['month'], '2026-03')
        self.click(self.command(revised, 'Перевірити'))
        self.store.set_activity(self.a, service.service_id, '2026-08', False, expected_revision=resumed.revision)
        revised_facts = self.native_facts()
        self.click(revised.save)
        self.assertIn('Послуга змінилася', self.error_text(revised))
        self.assertEqual('2026-03', revised.text('month'))
        self.assertEqual(revised_facts, self.native_facts())
        revised.close()
        shell.services.refresh()

        valid = self.open(page, row)
        self.fill(valid.entries['month'], '2026-03')
        self.click(self.command(valid, 'Перевірити'))
        self.click(valid.save)
        self.assertFalse(self.is_open(valid))
        for month, active in (('2026-02', True), ('2026-03', False), ('2026-05', False), ('2026-06', True)):
            self.assertEqual(active, workflow.resolve_service(service.service_id, month).activity.active)
            services = self.periods.editor(self.a, month).services
            self.assertEqual(active, any(item.service.service_id == service.service_id for item in services))
