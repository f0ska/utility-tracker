"""Native GTK catalogue flows backed by isolated SQLite data."""
# ruff: noqa: E402
# pyright: reportMissingImports=false
import warnings
from datetime import datetime
from decimal import Decimal
from inspect import getmembers_static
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

    @staticmethod
    def _find(root, kind, caption):
        return next(widget for widget in descendants(root)
                    if isinstance(widget, kind) and widget.get_label() == caption)

    def _click(self, root, caption):
        control = self._find(root, Gtk.Button, caption)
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

        self._click(self.window, 'Редагувати послугу')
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

    def test_tariff_filters_and_dated_edit_preserve_the_untouched_future_price(self):
        service = self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('electricity', 'Електропостачання')), (), ('Енергомережа',)
        )
        self.workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Водопостачання')), (), ('Водоканал',)
        )
        self.catalogue.refresh()
        # Select the service card that offers the initial tariff context.
        button = self._find(self.window, Gtk.Button, 'Відкрити послугу')
        self.assertEqual(service.title, next(item.get_title() for item in descendants(self.window)
                         if hasattr(item, 'get_title') and item.get_title() == service.title))
        for candidate in descendants(self.window):
            if isinstance(candidate, Gtk.Button) and candidate.get_label() == button.get_label():
                parent = candidate.get_parent()
                while parent is not None and not hasattr(parent, 'get_title'):
                    parent = parent.get_parent()
                if parent is not None and parent.get_title() == service.title:
                    candidate.emit('clicked')
                    break
        self._click(self.window, 'Новий тариф')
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
            self._field(component, 'Ціна, грн за одиницю').set_text(price)
        self._click(modal, 'Створити тариф')
        plan, = self.workflows.list_service_tariff_plans()
        self.assertEqual({'Денна', 'Нічна'}, {role.title for role in plan.measurement_roles})
        self.assertEqual({'кВт·год'}, {role.unit for role in plan.measurement_roles})
        form = self.workflows.plan_form(plan.plan_id)
        preview = self.workflows.preview_plan(form, (
            SharedRateEdit('1', '2027-01-01', Decimal('5')),
            SharedRateEdit('2', '2027-01-01', Decimal('3')),
        ))
        self.workflows.confirm_plan(preview, False)
        self.catalogue.refresh()
        self._click(self.window, 'Змінити тариф')
        modal = self._modal('Змінити тариф')
        day = self._field(modal, 'Денна, грн/кВт·год')
        night = self._field(modal, 'Нічна, грн/кВт·год')
        self.assertEqual(('4', '2'), (day.get_text(), night.get_text()))
        day.set_text('6')
        self._field(modal, 'Дата застосування (РРРР-ММ-ДД)').set_text('2027-01-01')
        self.assertEqual(('6', '3'), (day.get_text(), night.get_text()))
        self._click(modal, 'Зберегти зміни')
        plan, = self.workflows.list_service_tariff_plans()
        self.assertEqual(((Decimal('4'), Decimal('6')), (Decimal('2'), Decimal('3'))),
                         tuple(tuple(rate.value for rate in component.rates) for component in plan.components))
        self.assertIn('2027-01-01 · 6 грн/кВт·год',
                      {label.get_label() for label in descendants(self.window) if isinstance(label, Gtk.Label)})
        self._click(self.window, 'Змінити тариф')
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
        self._click(self.window, 'Назад до тарифів')
        page = self.catalogue.pages['tariffs']
        toggle = next(widget for widget in descendants(page) if isinstance(widget, Gtk.ToggleButton))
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
        self._find(page, Gtk.Button, 'Відкрити тариф')
        self.assertEqual([], [str(item.message) for item in gtk_warnings
                              if 'G_VALUE_HOLDS_INT' in str(item.message)])
