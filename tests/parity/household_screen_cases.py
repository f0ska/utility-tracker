"""Scenarios of the shared household screens, run through the controls of each desktop.

Beside the controls of HouseholdCases a harness supplies open_shell(workflow),
command(editor, caption), dismiss(editor), error_text(owner), set_number(editor, key, value),
focused(control) and is_open(editor).
"""
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import HouseholdStreamInput
from composition import build_desktop_application
from core.households import HouseholdError
from core.service_catalogue import CatalogService
from presentation.households.management import HouseholdManagementScreen
from presentation.households.meters import HouseholdMetersScreen
from presentation.households.selection import MANAGEMENT_CHOICE

ADD_HOUSEHOLD = 'Додати оселю'
ADD_METER = 'Додати лічильник'


class HouseholdScreenCases:
    def make_shared_page(self: Any, kind, workflow, view):
        """Return the view of one screen outside the main window."""
        def ignore(*_args) -> None:
            pass

        screen = (HouseholdManagementScreen if kind == 'management' else HouseholdMetersScreen)(
            workflow, view, ignore, open_final_period=ignore,
        )
        screen.refresh()
        return view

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
        stream = next(row for row in self.workflow.list_streams() if row.stream.stream_id == 'a')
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
