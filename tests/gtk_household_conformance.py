"""GTK household controls run against the actual shared workflow and adapters."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
from decimal import Decimal
from typing import Any, cast
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from app_gtk import UtilityTrackerApp
from application.composition import DesktopApplication
from application.desktop_interfaces import DesktopWorkflows
from tests.parity import household_cases
from ui.households import (
    GtkHouseholdAccounts,
    GtkHouseholdMeters,
    GtkHouseholdServices,
    GtkHouseholdShell,
    GtkHouseholdTariffs,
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
        constructors = {'shell': GtkHouseholdShell, 'services': GtkHouseholdServices, 'accounts': GtkHouseholdAccounts, 'tariffs': GtkHouseholdTariffs, 'meters': GtkHouseholdMeters}
        page = constructors[kind](cast(DesktopWorkflows, self.workflow), lambda: None)
        page.refresh()
        self.pages.append(page)
        return page

    def close_pages(self):
        for page in self.pages:
            for editor in page.dialogs:
                editor.window.destroy()
        self.drain()

    def click(self, control):
        self.assertTrue(control.get_sensitive())
        control.emit('clicked')
        self.drain()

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

    def test_empty_month_shell_save_and_stale_dialog(self):
        from ui.period_form import GtkPeriodForm
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(desktop=DesktopApplication(self.workflow))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        app.build_ui()
        new = self.open(app.household_shell, 'new')
        self.submit(new, name='Empty')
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
        self.click(next(w for w in descendants(payment.widget) if isinstance(w, Gtk.Button) and w.get_label() != 'Скасувати'))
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
