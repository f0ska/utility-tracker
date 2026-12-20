"""Native GTK catalogue flows backed by isolated SQLite data."""
# ruff: noqa: E402
# pyright: reportMissingImports=false
import warnings
from datetime import datetime
from decimal import Decimal
from inspect import getmembers_static
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_type_hints
from unittest import TestCase

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from application.catalogue_storage import CatalogServiceCommand
from application.desktop.household_contract import SharedRateEdit
from composition import build_desktop_application
from core.service_catalogue import CatalogService, ProviderCutoff
from gtk_ui.catalogue_editors import CatalogueEditors
from gtk_ui.service_catalogue import GtkCatalogue
from tests.gtk_form_style_conformance import assert_muted_breadcrumb, settle
from tests.gtk_household_controls import (
    catalogue_card,
    catalogue_control,
    catalogue_inline_buttons,
    catalogue_menu_items,
)


def descendants(root):
    child = root.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


class GtkCatalogueWorkflowContractTests(TestCase):
    def test_constructor_workflow_contracts_match_catalogue_responsibilities(self):
        editor_members = {
            'list_suppliers', 'list_service_types', 'list_provider_offerings',
            'plan_form', 'preview_plan', 'confirm_plan', 'context', 'create_plan',
            'copy_plan', 'cancel_plan', 'create_provider', 'catalogue_form', 'submit_catalogue',
        }
        screen_members = editor_members | {
            'list_catalog_services', 'list_provider_services', 'list_service_tariff_plans',
            'list_plans', 'list_provider_cutoffs', 'list_utility_plans', 'rename_provider',
            'prepare_provider_cutoff', 'commit_provider_cutoff',
            'save_catalog_service_with_providers', 'create_service_tariff_plan',
        }
        for consumer, expected in ((GtkCatalogue, screen_members), (CatalogueEditors, editor_members)):
            with self.subTest(consumer=consumer.__name__):
                contract = get_type_hints(consumer.__init__)['workflows']
                members = {name: value for name, value in getmembers_static(contract) if not name.startswith('_')}
                self.assertEqual(expected, members.keys())
                context = members['context']
                self.assertIsInstance(context, property)
                self.assertIsNone(context.fset)


class GtkServiceCatalogueConformanceTests(TestCase):
    def setUp(self):
        Gtk.init()
        directory = self.enterContext(TemporaryDirectory())
        now = datetime(2026, 12, 7)
        self.workflows = build_desktop_application(database=Path(directory) / 'preview.sqlite',
                                                   clock=lambda: now).workflows
        self.catalogue = GtkCatalogue(self.workflows, today=now.date)
        self.catalogue.refresh()
        self.window = Gtk.Window()
        self.addCleanup(self.window.destroy)
        self.window.set_child(self.catalogue.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    @staticmethod
    def _find(root, kind, caption):
        return next(widget for widget in descendants(root)
                    if isinstance(widget, kind) and widget.get_label() == caption)

    def _click(self, root, caption, *, in_menu=False):
        if in_menu:
            self.assertFalse(catalogue_inline_buttons(root, caption), caption)
            (menu, control), = catalogue_menu_items(root, caption)
            menu.popup()
        else:
            control = catalogue_control(root, caption, open_popup=True)
        self.assertTrue(control.get_sensitive(), caption)
        control.emit('clicked')
        while GLib.MainContext.default().iteration(False):
            pass

    def _modal(self, title):
        return next(window for window in getattr(Gtk.Window, 'list_toplevels')()
                    if window.get_transient_for() == self.window and window.get_title() == title)

    def _field(self, modal, title):
        return self._find(modal, Gtk.Label, title).get_mnemonic_widget()

    def _add_draft(self, modal, name):
        self._field(modal, 'Назва нового постачальника').set_text(name)
        self._click(modal, 'Додати')
        return self._find(modal, Gtk.CheckButton, f'{name} · новий')

    def test_provider_and_offering_cutoff_drafts_require_fresh_confirmation(self):
        provider = self.workflows.create_provider('Мережа').supplier_id
        for key, title in (('water', 'Вода'), ('heat', 'Тепло')):
            self.workflows.save_catalog_service_with_providers(
                CatalogServiceCommand(CatalogService(key, title)), (provider,), (),
            )
        self.catalogue.widget.set_current_page(1)
        self.catalogue.refresh()
        page = self.catalogue.pages['providers']
        month_caption = 'Перший місяць без послуги (РРРР-ММ)'
        confirm_caption = 'Підтвердити припинення'

        self._click(page, 'Припинити пропозицію «Вода»')
        modal = self._modal('Припинити пропозицію')
        month = self._field(modal, month_caption)
        month.set_text('2027-01')
        self._click(modal, 'Перевірити')
        confirm = self._find(modal, Gtk.Button, confirm_caption)
        self.assertTrue(confirm.get_sensitive())
        month.set_text('2027-02')
        self.assertFalse(confirm.get_sensitive())
        confirm.emit('clicked')
        self.assertEqual((), self.workflows.list_provider_cutoffs())
        self._click(modal, 'Перевірити')
        self._click(modal, 'Закрити')
        self.assertEqual((), self.workflows.list_provider_cutoffs())

        for control, title, cutoff, service in (
            ('Припинити пропозицію «Вода»', 'Припинити пропозицію', '2027-02', 'water'),
            ('Припинити роботу постачальника', 'Припинити роботу постачальника', '2027-03', None),
        ):
            self._click(page, control)
            modal = self._modal(title)
            self._field(modal, month_caption).set_text(cutoff)
            self._click(modal, 'Перевірити')
            self._click(modal, confirm_caption)
            self.assertIn(ProviderCutoff(provider, service, cutoff), self.workflows.list_provider_cutoffs())
        self._find(page, Gtk.Label, 'Окреме припинення пропозиції з 2027-02.')
        self._find(page, Gtk.Label, 'Пропозиція недоступна з 2027-03.')
        self._find(page, Gtk.Label, 'Постачальник припиняє роботу з 2027-03.')
        self.assertFalse(list(catalogue_menu_items(page, 'Припинити пропозицію «Вода»')))
        self.assertFalse(list(catalogue_menu_items(page, 'Припинити роботу постачальника')))
        self.assertTrue(list(catalogue_menu_items(page, 'Припинити пропозицію «Тепло»')))

    def test_service_submission_writes_only_selected_drafts_and_retains_stale_edit(self):
        self._click(self.window, 'Додати послугу')
        modal = self._modal('Нова послуга')
        form_widgets = list(descendants(modal))
        self.assertLess(
            form_widgets.index(self._field(modal, 'Назва нового постачальника')),
            form_widgets.index(self._find(modal, Gtk.Button, 'Створити послугу')),
        )
        self._field(modal, 'Назва послуги').set_text('Водопостачання')
        self.assertFalse(self._find(modal, Gtk.Button, 'Створити послугу').get_sensitive())
        self._add_draft(modal, 'Не зберігати').set_active(False)
        self._add_draft(modal, 'Міськводоканал')
        self.assertEqual((), self.workflows.list_suppliers())
        self._click(modal, 'Створити послугу')
        service, = self.workflows.list_catalog_services()
        provider, = self.workflows.list_suppliers()
        self.assertEqual('Міськводоканал', provider.name)
        self.assertEqual((provider.supplier_id,), tuple(item.provider_id for item in self.workflows.list_provider_services()))
        services = self.catalogue.pages['services']
        card = catalogue_card(services, 'Водопостачання')
        self.assertEqual([], [w.get_label() for w in descendants(services) if isinstance(w, Gtk.Button)
                              and ('Назад' in (w.get_label() or '') or w.get_label() == 'Відкрити послугу')])

        self._click(card, 'Редагувати', in_menu=True)
        modal = self._modal('Редагувати послугу')
        self.assertEqual('Водопостачання', self._field(modal, 'Назва послуги').get_text())
        self._field(modal, 'Назва послуги').set_text('Холодна вода')
        self._add_draft(modal, 'Інший водоканал')
        self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService(service.catalog_service_id, 'Питна вода', service.revision), service.revision), (), ()
        )
        self._click(modal, 'Зберегти зміни')
        self.assertEqual('Холодна вода', self._field(modal, 'Назва послуги').get_text())
        self.assertTrue(self._find(modal, Gtk.CheckButton, 'Інший водоканал · новий').get_active())
        self.assertEqual((provider,), self.workflows.list_suppliers())
        self.assertIn('Дані змінилися. Відкрийте форму знову.',
                      {label.get_label() for label in descendants(modal) if isinstance(label, Gtk.Label)})
        self._click(modal, 'Закрити')
        self.assertEqual('Питна вода', self.workflows.list_catalog_services()[0].title)
        self.catalogue.refresh()
        card = catalogue_card(services, 'Питна вода')
        self._click(card, 'Редагувати', in_menu=True)
        modal = self._modal('Редагувати послугу')
        self._field(modal, 'Назва послуги').set_text('Холодна вода')
        self._click(modal, 'Зберегти зміни')
        self._find(services, Gtk.Label, 'Послуги')
        catalogue_card(services, 'Холодна вода')
        self.assertEqual('Холодна вода', self.workflows.list_catalog_services()[0].title)

    def test_provider_card_locks_creation_and_lists_tariffs_without_menu_links(self):
        self.window.set_default_size(450, 500)
        tariffs = self.catalogue.pages['tariffs']
        create, = catalogue_inline_buttons(tariffs, 'Новий тариф')
        self.assertFalse(create.get_sensitive())
        self.assertTrue(create.has_css_class('btn-primary'))
        self.assertFalse(list(catalogue_menu_items(tariffs, 'Новий тариф')))
        provider = self.workflows.create_provider('Мережа')
        other = self.workflows.create_provider('Інша мережа')
        self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('unrelated', 'Чужа послуга')), (other.supplier_id,), (),
        )
        self.catalogue.refresh()
        self.catalogue.widget.set_current_page(1)
        providers = self.catalogue.pages['providers']
        card = catalogue_card(providers, provider.name)
        (menu, rename), = catalogue_menu_items(card, 'Редагувати назву')
        settle()
        menu.popup()
        settle()
        self.assertTrue(rename.get_mapped())
        self.assertEqual(1, rename.get_child().get_layout().get_line_count())
        menu.popdown()
        menu, add_tariff = next(catalogue_menu_items(card, 'Додати тариф'))
        self.assertFalse(add_tariff.get_sensitive())
        self._click(card, 'Додати послугу', in_menu=True)
        self.assertFalse(menu.get_popover().get_visible())
        modal = self._modal('Нова послуга')
        locked = self._field(modal, 'Постачальник')
        self.assertEqual(provider.supplier_id, locked.get_selected_key())
        self.assertFalse(locked.get_sensitive())
        self._field(modal, 'Назва послуги').set_text('Підключена послуга')
        self._find(modal, Gtk.CheckButton, other.name).set_active(True)
        self._add_draft(modal, 'Ще одна мережа')
        self._click(modal, 'Створити послугу')
        self.assertEqual(1, self.catalogue.widget.get_current_page())
        card = catalogue_card(providers, provider.name)
        self._find(card, Gtk.Label, 'Послуга: Підключена послуга')
        created = next(record for record in self.workflows.list_catalog_services()
                       if record.title == 'Підключена послуга')
        ids = {item.provider_id for item in self.workflows.list_provider_services()
               if item.catalog_service_id == created.catalog_service_id}
        self.assertEqual({record.supplier_id for record in self.workflows.list_suppliers()}, ids)

        self._click(card, 'Додати тариф', in_menu=True)
        modal = self._modal('Новий тариф')
        locked = self._field(modal, 'Постачальник')
        self.assertEqual(provider.supplier_id, locked.get_selected_key())
        self.assertFalse(locked.get_sensitive())
        service = self._field(modal, 'Послуга')
        self.assertFalse(service.set_selected_key('unrelated'))
        self.assertTrue(service.set_selected_key(created.catalog_service_id))
        self._field(modal, 'Назва тарифу').set_text('Мережевий тариф')
        self._field(modal, 'Назва складової').set_text('Плата')
        self._field(modal, 'Ціна, грн/місяць').set_text('20')
        self._click(modal, 'Створити тариф')
        plan, = self.workflows.list_service_tariff_plans()
        self.assertEqual((provider.supplier_id, created.catalog_service_id), (plan.provider_id, plan.catalog_service_id))
        tariffs = self.catalogue.pages['tariffs']
        heading = 'Тарифи > Мережевий тариф'
        title = self._find(tariffs, Gtk.Label, heading)
        assert_muted_breadcrumb(self, title, 'Тарифи')
        back, = catalogue_inline_buttons(tariffs, '← Назад')
        self.assertIs(title.get_parent(), back.get_parent().get_parent())
        self._click(tariffs, '← Назад')
        self.catalogue.widget.set_current_page(1)
        card = catalogue_card(providers, provider.name)
        self._find(card, Gtk.Label, 'Тариф: Мережевий тариф')
        self.assertFalse(list(catalogue_menu_items(card, 'Мережевий тариф')))

    def test_tariff_filters_and_dated_edit_preserve_the_untouched_future_price(self):
        service = self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('electricity', 'Електропостачання')), (), ('Енергомережа',)
        )
        self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Водопостачання')), (), ('Водоканал',)
        )
        self.catalogue.refresh()
        # Select the service card that offers the initial tariff context.
        services = self.catalogue.pages['services']
        card = catalogue_card(services, service.title)
        self._click(card, 'Додати тариф', in_menu=True)
        modal = self._modal('Новий тариф')
        self.assertEqual(service.catalog_service_id, self._field(modal, 'Послуга').get_selected_key())
        self.assertTrue(self._field(modal, 'Постачальник').get_selected_key())
        self._field(modal, 'Назва тарифу').set_text('Двозонний')
        next(widget for widget in descendants(modal) if isinstance(widget, Gtk.SpinButton)).set_value(2)
        components = [widget for widget in descendants(modal) if hasattr(widget, 'get_title')
                      and widget.get_title() in ('Складова 1', 'Складова 2')]
        for component, name, price in zip(components, ('Денна', 'Нічна'), ('4', '2'), strict=True):
            self._field(component, 'Назва складової').set_text(name)
            kind = self._field(component, 'Спосіб розрахунку')
            self.assertTrue(kind.set_selected_key('metered'))
            self._field(component, 'Одиниця вимірювання').set_text('кВт·год')
            self._field(component, 'Назва регістра').set_text(name)
            self._field(component, 'Ресурс лічильника').set_selected_key('electricity')
            self._field(component, 'Призначення регістра').set_text('День' if name == 'Денна' else 'Ніч')
            self._field(component, 'Ціна, грн за одиницю').set_text(price)
        purpose = self._field(components[1], 'Призначення регістра')
        purpose.set_text('Основний')
        self._click(modal, 'Створити тариф')
        self.assertTrue(modal.get_visible())
        self.assertEqual((), self.workflows.list_service_tariff_plans())
        if environ.get('GTK_FORM_RENDER_DIR'):
            from tests.gtk_surface_routes_conformance import capture_modal_widths

            capture_modal_widths(self, modal, 'tariff-group-invalid')
        purpose.set_text('Ніч')
        self._click(modal, 'Створити тариф')
        plan, = self.workflows.list_service_tariff_plans()
        self.assertEqual({'Денна', 'Нічна'}, {role.title for role in plan.measurement_roles})
        self.assertEqual({'electricity:1:day', 'electricity:1:night'}, {role.role_key for role in plan.measurement_roles})
        self.assertEqual({'кВт·год'}, {role.unit for role in plan.measurement_roles})
        form = self.workflows.plan_form(plan.plan_id)
        preview = self.workflows.preview_plan(form, (
            SharedRateEdit('1', '2027-01-01', Decimal('5')),
            SharedRateEdit('2', '2027-01-01', Decimal('3.0000')),
        ))
        self.workflows.confirm_plan(preview, False)
        self.catalogue.refresh()
        self._click(self.catalogue.pages['tariffs'], 'Змінити тариф', in_menu=True)
        modal = self._modal('Змінити тариф')
        day = self._field(modal, 'Денна, грн/кВт·год')
        night = self._field(modal, 'Нічна, грн/кВт·год')
        self.assertEqual(('4', '2'), (day.get_text(), night.get_text()))
        day.set_text('6')
        self._field(modal, 'Дата застосування (РРРР-ММ-ДД)').set_text('2027-01-01')
        self.assertEqual(('6', '3.0000'), (day.get_text(), night.get_text()))
        self._click(modal, 'Зберегти зміни')
        plan, = self.workflows.list_service_tariff_plans()
        self.assertEqual(((Decimal('4'), Decimal('6')), (Decimal('2'), Decimal('3'))),
                         tuple(tuple(rate.value for rate in component.rates) for component in plan.components))
        grid_day, grid_night = [node for node in descendants(self.catalogue.pages['tariffs'])
                                if isinstance(node, Gtk.Grid) and node.has_css_class('details-grid')]
        for grid, future, current in ((grid_day, '6', '4'), (grid_night, '3.0000', '2')):
            self.assertEqual(('Діє з', 'Ціна', 'Одиниця'),
                             tuple(grid.get_child_at(column, 0).get_text() for column in range(3)))
            self.assertEqual(('2027-01-01', future, 'грн/кВт·год'),
                             tuple(grid.get_child_at(column, 1).get_text() for column in range(3)))
            self.assertEqual(current, grid.get_child_at(1, 2).get_text())
        self._click(self.catalogue.pages['tariffs'], 'Змінити тариф', in_menu=True)
        modal = self._modal('Змінити тариф')
        self._field(modal, 'Нічна, грн/кВт·год').set_text('8')
        self._field(modal, 'Дата застосування (РРРР-ММ-ДД)').set_text('2027-01-01')
        form = self.workflows.plan_form(plan.plan_id)
        preview = self.workflows.preview_plan(form, (SharedRateEdit('2', '2027-01-01', Decimal('7')),))
        self.workflows.confirm_plan(preview, False)
        self._click(modal, 'Зберегти зміни')
        self.assertEqual('8', self._field(modal, 'Нічна, грн/кВт·год').get_text())
        self.assertEqual(Decimal('7'), self.workflows.list_service_tariff_plans()[0].components[1].rates[-1].value)
        self.assertIn('Дані змінилися. Відкрийте форму знову.',
                      {label.get_label() for label in descendants(modal) if isinstance(label, Gtk.Label)})
        self._click(modal, 'Закрити')
        gtk_warnings = self.enterContext(warnings.catch_warnings(record=True))
        warnings.filterwarnings('always', message=r"g_value_get_int:.*G_VALUE_HOLDS_INT")
        self._find(self.catalogue.pages['tariffs'], Gtk.Label, 'Тарифи > Двозонний')
        self._click(self.catalogue.pages['tariffs'], '← Назад')
        page = self.catalogue.pages['tariffs']
        create, = catalogue_inline_buttons(page, 'Новий тариф')
        self.assertTrue(create.get_sensitive())
        toggle = self._find(page, Gtk.Label, 'Розгорнути').get_ancestor(Gtk.ToggleButton)
        reset = self._find(page, Gtk.Button, 'Скинути')
        provider_filter = self._field(page, 'Постачальник')
        service_filter = self._field(page, 'Послуга')
        self.assertFalse(toggle.get_active())
        self.assertFalse(service_filter.get_mapped())
        self.assertFalse(reset.get_sensitive())
        self._find(toggle, Gtk.Label, 'Розгорнути')
        self._find(page, Gtk.Label, 'Усі записи')

        toggle.emit('clicked')
        self.assertTrue(service_filter.get_mapped())
        self._find(toggle, Gtk.Label, 'Згорнути')
        self.assertTrue(provider_filter.set_selected_key(plan.provider_id))
        self.assertTrue(service_filter.set_selected_key('water'))
        self._find(page, Gtk.Label, 'Активних: 2')
        self._find(page, Gtk.Label, 'Енергомережа · Водопостачання')
        self._find(page, Gtk.Label, 'Тарифів за цими фільтрами немає.')

        toggle.emit('clicked')
        self.assertFalse(service_filter.get_mapped())
        self.assertEqual('water', service_filter.get_selected_key())
        self._find(page, Gtk.Label, 'Тарифів за цими фільтрами немає.')
        self._click(page, 'Скинути')
        self.assertFalse(toggle.get_active())
        self.assertFalse(reset.get_sensitive())
        self.assertEqual(('', ''), (provider_filter.get_selected_key(), service_filter.get_selected_key()))
        self._find(page, Gtk.Label, 'Активних: 0')
        (menu, history), = catalogue_menu_items(page, 'Історія змін')
        (edit_menu, edit), = catalogue_menu_items(page, 'Змінити тариф')
        self.assertIs(menu, edit_menu)
        separator = history.get_prev_sibling()
        self.assertIsInstance(separator, Gtk.Separator)
        self.assertEqual(edit, separator.get_prev_sibling())
        self.assertTrue(provider_filter.set_selected_key(plan.provider_id))
        self.assertTrue(service_filter.set_selected_key(service.catalog_service_id))
        self._click(page, 'Історія змін')
        self._find(page, Gtk.Label, 'Тарифи > Двозонний')
        self._click(page, '← Назад')
        self.assertEqual(plan.provider_id, self._field(page, 'Постачальник').get_selected_key())
        self.assertEqual(service.catalog_service_id, self._field(page, 'Послуга').get_selected_key())

        self.catalogue.shared_plans_allowed = lambda: True
        self.catalogue.refresh()
        shared, = catalogue_inline_buttons(page, 'Спільні тарифні плани')
        shared.emit('clicked')
        title = self._find(page, Gtk.Label, 'Тарифи > Спільні тарифні плани')
        assert_muted_breadcrumb(self, title, 'Тарифи')
        back, = catalogue_inline_buttons(page, '← Назад')
        create, = catalogue_inline_buttons(page, 'Новий план')
        self.assertIs(title.get_parent(), back.get_parent().get_parent())
        self.assertIs(back.get_parent(), create.get_parent())
        self.assertTrue(create.has_css_class('btn-primary'))
        self._click(page, '← Назад')
        self.assertEqual(plan.provider_id, self._field(page, 'Постачальник').get_selected_key())
        self.assertEqual(service.catalog_service_id, self._field(page, 'Послуга').get_selected_key())
        self.assertEqual([], [str(item.message) for item in gtk_warnings
                              if 'G_VALUE_HOLDS_INT' in str(item.message)])
