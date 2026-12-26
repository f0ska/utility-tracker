"""Real Qt household controls share the GTK observation scenarios."""
from datetime import datetime
from decimal import Decimal
from typing import Any
from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QPushButton,
    QWidget,
)
from shiboken6 import isValid

from application.desktop.contract import ActionKey
from composition.launch import WorkspaceLaunch
from core.metering import MeasurementChannel
from core.payments import PaymentAmountChoice
from qt_ui.billing_forms import QtBilledForm, QtPaymentForm
from qt_ui.controls import CopyAmountButton
from qt_ui.period_form import QtPeriodForm
from qt_ui.shell import QtShell
from qt_ui.views import QtPage, QtSelectorView
from tests.household_records import (
    add_stream,
    disconnect_service,
    list_streams,
    streams,
)
from tests.parity import catalogue_cases, household_cases, household_screen_cases
from tests.qt_dialog_helpers import open_windows, rendered_labels


class QtHouseholdConformanceTests(
    household_screen_cases.HouseholdScreenCases, catalogue_cases.CatalogueCases, household_cases.HouseholdCases,
):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_page(self, kind):
        if kind == 'tariffs':
            shell = self.open_shell(self.workflow)
            shell.switch_tab('catalogue')
            page: Any = shell.catalogue.view.pages['tariffs']
            self.click(page.controls['shared'])
        else:
            page = self.make_shared_page(kind, self.workflow, self.new_view())
        self.pages.append(page)
        return page

    def close_pages(self):
        for page in self.pages:
            page.widget.close()
        for window in QApplication.topLevelWidgets():
            window.close()
        self.app.processEvents()

    def click(self, control):
        self.assertTrue(control.isEnabled())
        control.click()
        self.app.processEvents()

    def choose(self, control, key):
        index = control.index_of(key)
        self.assertGreaterEqual(index, 0)
        control.setCurrentIndex(index)
        self.app.processEvents()

    def submit(self, editor, **values):
        for key, value in values.items():
            self.fill(editor.entries[key], value)
        self.click(editor.save)
        if isValid(editor.error):  # an accepted form closes with its window
            self.assertEqual('', self.rendered(editor.error))

    def fill(self, entry, value):
        entry.setText(value)

    def rendered(self, widget):
        if isinstance(widget, QLabel):
            return widget.text()
        if not isinstance(widget, QWidget):
            widget = widget.parentWidget()
        values = [w.text() for w in widget.findChildren(QLabel)]
        values += [w.text() for w in widget.findChildren(CopyAmountButton)]
        return '\n'.join(values)

    def find_button(self, widget, caption):
        if not isinstance(widget, QWidget):
            widget = widget.parentWidget()
        return next(w for w in widget.findChildren(QPushButton) if w.text() == caption)

    def shell(self, *, catalogue_only=False):
        dialogs, effects = Mock(), Mock()
        shell = QtShell(self.workflow, effects, catalogue_only=catalogue_only)
        setattr(shell, 'show_error_dialog', dialogs.show_error)
        setattr(shell, 'show_success_dialog', dialogs.show_info)
        self.addCleanup(shell.close)
        return shell, dialogs, effects

    @staticmethod
    def selector(shell):
        view = shell.household_selector.view
        assert isinstance(view, QtSelectorView)
        return view.selector

    def make_period_dialog(self, form):
        def submit(command):
            self.workflow.submit_period(command)
        dialog = QtPeriodForm(form, submit, lambda: None)
        self.addCleanup(dialog.close)
        return dialog

    def entry_text(self, entry):
        return entry.text()

    def control_enabled(self, control):
        return control.isEnabled()

    # Shared screens

    def open_shell(self, workflow, database=None):
        self.workflow = workflow
        shell, _, _ = self.shell(catalogue_only=WorkspaceLaunch(database).catalogue_only)
        shell.show()
        self.app.processEvents()
        return shell

    def new_view(self):
        view = QtPage()
        view.widget.show()
        return view

    def command(self, editor, caption):
        return self.find_button(editor.window, caption)

    def dismiss(self, editor):
        QTest.keyClick(editor.window, Qt.Key.Key_Escape)
        self.app.processEvents()

    def error_text(self, owner):
        self.assertEqual(bool(owner.error.text()), not owner.error.isHidden())
        return owner.error.text()

    def set_number(self, editor, key, value):
        editor.numbers[key].setValue(value)
        self.app.processEvents()

    def focused(self, control):
        return control.window().focusWidget() is control

    def is_open(self, editor):
        return editor.window in open_windows()

    def caption(self, command):
        return command.text()

    def toggle(self, check):
        check.click()
        self.app.processEvents()

    def shown_catalogue_page(self, shell):
        return shell.catalogue.view.widget.currentWidget()

    def selected_tab(self, page):
        return page.tabs.currentIndex()

    def test_native_financial_validation_recovery(self):
        shell, dialogs, _ = self.shell()
        service = self.services[self.a].service_id
        def open_form(kind):
            if kind == 'payment':
                shell.open_payment_form('2026-01', service)
            elif kind == 'billed':
                shell.open_billed_form('2026-01', service)
            window = open_windows()[-1]
            dialog = window.current_view
            ids = {'payment': 'payment-submit', 'billed': 'billed-submit'}
            fields = {name: getattr(dialog, '_' + name) for name in ('amount',) if hasattr(dialog, '_' + name)}
            if kind == 'payment':
                assert isinstance(dialog, QtPaymentForm)
                fields['amount'] = dialog._custom
            result = {'fields': fields, 'submit': dialog.findChild(QPushButton, ids[kind]), 'visible': window.isVisible}
            if kind == 'payment':
                assert isinstance(dialog, QtPaymentForm)
                button = dialog._options[PaymentAmountChoice.CUSTOM]
                result.update(custom=lambda: button.setChecked(True), selected=button.isChecked)
            return result
        self.exercise_native_skip_recovery(lambda caption: self.click(self.find_button(shell.dashboard.widget, caption)), dialogs.show_error)
        def account_editor(key):
            services: Any = shell.services.view
            shell.switch_tab('services')
            self.click(services.controls['accounts'])
            self.click(services.controls[self.accounts[self.a].account_id])
            editor = self.open(shell.accounts.view, key)
            if key == 'adjustment':
                self.fill(editor.entries['month'], '2026-01')
            return editor
        self.exercise_native_financial_recovery(open_form, dialogs.show_error, account_editor=account_editor)
        for window in open_windows():
            window.close()

    def test_form_widens_for_a_longer_choice(self):
        plain = self.accounts[self.a].account_id
        self.store.create_account(self.a, 'Рахунок із довгою назвою для оплати всіх послуг двох квартир')
        page: Any = self.make_page('services')
        self.click(page.controls[self.services[self.a].service_id, 'open'])
        editor: Any = self.open(page, 'replace-account')
        width, choice = editor.window.width(), editor.choices['target']
        self.choose(choice, next(row.account_id for row in self.workflow.list_accounts() if row.account_id != plain))
        for _ in range(5):
            self.app.processEvents()
        self.assertGreater(editor.window.width(), width)
        self.assertLessEqual(choice.mapTo(editor.window, choice.rect().bottomRight()).x(), editor.window.width())
        self.assertGreater(choice.width(), choice.fontMetrics().horizontalAdvance(choice.currentText()))

    def test_native_saved_role_report_clipboard(self):
        household, service, account, plan = self.saved_role_fixture()
        shell, _, effects = self.shell()
        self.choose(self.selector(shell), household)
        def observe():
            before = self.native_facts()
            shell.open_dashboard_details('2026-01')
            text = self.rendered(shell.details.widget)
            for literal in ('Ніч', 'День', '100', '250', '50.00'):
                self.assertIn(literal, text)
            self.assertNotIn('999', text)
            shell.open_quick_report('2026-01')
            report = open_windows()[-1].current_view
            copy = next(b for b in report.findChildren(QPushButton) if b.property('copyPayload') == 'RPT-1 100 250')
            effects.copy.reset_mock()
            self.click(copy)
            effects.copy.assert_called_once_with('RPT-1 100 250')
            self.assertEqual(before, self.native_facts())
            for window in open_windows():
                window.close()
        observe()
        self.change_saved_role_configuration(household, service, account, plan)
        self.restart_role_workflow(household)
        shell, _, effects = self.shell()
        observe()

    def test_native_retained_navigation_and_clipboard(self):
        shell, dialogs, effects = self.shell()
        shell.history.refresh()
        buttons = [self.find_button(shell.dashboard.widget, 'Детально'), self.find_button(shell.dashboard.widget, 'Швидкий звіт'), self.find_button(shell.history.widget, 'Детально'), self.find_button(shell.history.widget, self.workflow.history().export_label)]
        buttons.append(shell.dashboard.widget.findChildren(CopyAmountButton)[0])
        for button in buttons:
            button.setParent(shell)
        shell.open_quick_report('2026-01')
        report = open_windows()[-1].current_view
        copy = next(b for b in report.findChildren(QPushButton) if b.property('copyPayload'))
        self.click(copy)
        effects.copy.assert_called_once_with('110')
        for transition in ('b', 'a', 'reselect'):
            if transition == 'reselect':
                self.workflow.select_household(self.a)
            else:
                self.choose(self.selector(shell), self.b if transition == 'b' else self.a)
            before = self.native_facts()
            route, origin, count = shell.active_tab, shell.details_origin, len(open_windows())
            effects.copy.reset_mock()
            for button in buttons + [copy]:
                copy.setText('Копіювати')
                dialogs.show_error.reset_mock()
                self.click(button)
                dialogs.show_error.assert_called_once()
                self.assertEqual(route, shell.active_tab)
                self.assertEqual(origin, shell.details_origin)
                self.assertEqual(count, len(open_windows()))
                self.assertEqual('Копіювати', copy.text())
                effects.copy.assert_not_called()
                self.assertEqual(before, self.native_facts())
        self.workflow.select_household(self.b)
        shell.refresh_dashboard()
        self.click(self.find_button(shell.dashboard.widget, 'Детально'))
        self.assertIn('87.00', self.rendered(shell.details.widget))
        shell.open_quick_report('2026-01')
        fresh = open_windows()[-1].current_view
        self.click(next(b for b in fresh.findChildren(QPushButton) if b.property('copyPayload')))
        effects.copy.assert_called_once_with('107')
        for window in open_windows():
            window.close()

    def test_native_retained_history_authority(self):
        from unittest.mock import patch

        from qt_ui.history import QtHistory
        from tests.parity.history_cases import StubHistoryWorkflow

        shell, dialogs, _ = self.shell()
        pages = []
        def render(screen, callbacks):
            page = QtHistory(StubHistoryWorkflow(screen), callbacks)
            pages.append(page)
            self.addCleanup(page.widget.close)
            page.refresh()
            return self.find_button(page.widget, 'Детально')
        with patch.object(shell, 'open_history_details', wraps=shell.open_history_details) as opened:
            self.exercise_retained_history_authority(render, shell.open_retained_history_details, dialogs.show_error, lambda: (shell.active_tab, shell.details_origin))
            opened.assert_called_once_with('2026-01')
            self.assertIn('123.00', self.rendered(shell.details.widget))

    def test_native_period_validation_recovery(self):
        from unittest.mock import patch
        self.prepare_native_recovery()
        self.now = datetime(2026, 3, 21)
        shell, dialogs, _ = self.shell()
        shell.show_readings_entry_dialog('2026-02')
        dialog = open_windows()[-1].current_view
        with patch.object(shell, '_apply_refreshes', wraps=shell._apply_refreshes) as refreshed:
            self.exercise_native_period_recovery(dialog, lambda: dialogs.show_error.called, lambda: refreshed.called)

    def test_partial_period_switches_between_saved_and_new_readings(self):
        from datetime import date

        from adapters.household_ledger import HouseholdLedger
        from core.metering import MonthlyReading

        installed, = list_streams(self.meters, self.a)
        retiring = self.services[self.a].service_id
        self.prepare_native_recovery()
        disconnect_service(self.store, self.a, retiring, '2026-02', expected_revision=0)
        self.save_reading(
            'a', installed.episodes[0].episode_id, MonthlyReading('2026-02', self.values('120')),
            expected_revision=installed.revision,
        )
        terminal = self.periods.prepare_terminal(self.a, retiring, date(2026, 2, 28), resource_stop=False)
        self.periods.commit_terminal(terminal, ())
        HouseholdLedger(self.store, self.a).update_billed('2026-02', retiring, Decimal(0))
        self.now = datetime(2026, 3, 21)
        shell, _, _ = self.shell()
        shell.show_readings_entry_dialog()
        window, = open_windows()
        new = window.current_view
        self.assertIn('Fresh meter', rendered_labels(new))
        self.click(self.find_button(new, 'Збережені показники'))
        saved = window.current_view
        self.assertIsNot(new, saved)
        self.assertFalse(self.find_button(saved, 'Зберегти').isEnabled())
        self.click(self.find_button(saved, 'Нові показники'))
        self.assertIs(new, window.current_view)
        assert isinstance(new, QtPeriodForm)
        entry, = [entry for entry in new._entries.values() if entry.isEnabled()]
        self.fill(entry, '120')
        self.click(new._save)
        self.assertEqual([], open_windows())
        self.assertEqual(2, len(self.periods.read(self.a, '2026-02').charges))

    def test_saved_reading_is_corrected_and_rendered(self):
        self.save_february_reading()
        shell, dialogs, _ = self.shell()
        shell.open_dashboard_details('2026-02')
        shell.show_readings_entry_dialog('2026-02')
        window, = open_windows()
        form = window.current_view
        assert isinstance(form, QtPeriodForm)
        self.assertEqual('Редагування показників', window.windowTitle())
        entry, = form._entries.values()
        self.assertEqual('120', entry.text())
        self.fill(entry, 'bad')
        self.click(form._save)
        dialogs.show_error.assert_called_once()
        self.assertEqual('bad', entry.text())
        self.assertTrue(window.isVisible())
        self.fill(entry, '125')
        self.click(form._save)
        self.assertEqual([], open_windows())
        self.assertIn('125', self.rendered(shell.details.widget))

    def save_february_reading(self):
        self.now = datetime(2026, 3, 21)
        form = self.workflow.period_form('2026-02')
        self.workflow.submit_period(form.submission({
            field.key: '120' for group in form.groups for field in group.fields
        }))

    def test_history_payment_target_opens_its_charge(self):
        shell, _, _ = self.shell()
        self.click(shell.findChild(QPushButton, 'route-history'))
        target = self.workflow.history().periods[0].payment_targets[0]
        self.click(self.find_button(shell.history.widget, target.label))
        form = open_windows()[-1].current_view
        self.click(form.findChild(QPushButton, 'payment-submit'))
        self.assertEqual((), self.workflow.history().periods[0].payment_targets)
        self.assertNotIn(target.label, [
            button.text() for button in shell.history.widget.findChildren(QPushButton)
        ])

    def test_empty_month_shell_save_and_stale_dialog(self):
        self.now = datetime(2026, 3, 21)
        shell, dialogs, _ = self.shell()
        household = self.workflow.create_household(self.workflow.context, 'Empty').household_id
        shell._refresh_household_selector()
        self.choose(self.selector(shell), household)
        shell.show_readings_entry_dialog('2026-02')
        dialog = open_windows()[-1].current_view
        assert isinstance(dialog, QtPeriodForm)
        self.assertEqual({}, dialog._entries)
        self.click(dialog._save)
        self.assert_empty_month_facts(household, True)
        shell.show_readings_entry_dialog('2026-02')
        locked = open_windows()[-1].current_view
        assert isinstance(locked, QtPeriodForm)
        self.assertFalse(locked._save.isEnabled())
        self.now = datetime(2026, 4, 21)
        shell.show_readings_entry_dialog('2026-03')
        retained = open_windows()[-1].current_view
        assert isinstance(retained, QtPeriodForm)
        self.choose(self.selector(shell), self.b)
        self.click(retained._save)
        dialogs.show_error.assert_called()
        self.assertFalse(retained._save.isEnabled())
        self.assertEqual(0, self.conn.execute("SELECT count(*) FROM household_periods WHERE month='2026-03'").fetchone()[0])

    def test_neutral_startup_shell_creation_explicit_selection_and_routes(self):
        from composition import build_desktop_workflow

        self.conn.execute("UPDATE household_workspace_state SET workspace_kind='legacy', household_id=NULL")
        self.conn.commit()
        self.workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: self.now)
        shell, _, _ = self.shell()
        selector = self.selector(shell)
        assert selector is not None
        self.assertIsNone(selector.get_selected_key())
        self.assertEqual(['Оберіть оселю', 'A', 'B', '', 'Керування оселями'], [selector.itemText(i) for i in range(selector.count())])
        self.assertIn('Оберіть оселю, щоб продовжити.', self.rendered(shell._pages['dashboard']))
        self.assertFalse(shell.dashboard.widget.isVisibleTo(shell))
        readings = shell.findChild(QPushButton, 'open-period-form')
        assert readings is not None
        self.assertFalse(readings.isEnabled())
        self.choose(self.selector(shell), self.b)
        self.choose(self.selector(shell), self.a)
        for route in ('catalogue', 'meters', 'services', 'history', 'dashboard'):
            self.click(shell.findChild(QPushButton, 'route-' + route))
            self.assertEqual(route, shell.active_tab)
            self.assertTrue(shell._pages[route].isVisibleTo(shell))

    def test_real_shell_navigation_destinations_scoped_reports_and_locked_month(self):
        self.now = self.now.replace(month=3)
        shell, dialogs, effects = self.shell()
        for route in ('catalogue', 'meters', 'services', 'history', 'dashboard'):
            self.click(shell.findChild(QPushButton, 'route-' + route))
            self.assertEqual(route, shell.active_tab)
        self.assertIn('Water', self.rendered(shell.dashboard.widget))
        self.assertIn('Потрібні показники', self.rendered(shell.dashboard.widget))
        self.assertIn('a', self.rendered(shell.dashboard.widget))
        self.assertIn('0.00 грн', self.rendered(shell.history.widget))
        shell.open_dashboard_details('2026-01')
        self.assertIn('123.00', self.rendered(shell.details.widget))
        shell.show_readings_entry_dialog('2026-01')
        locked = open_windows()[-1].current_view
        assert isinstance(locked, QtPeriodForm)
        self.assertFalse(locked._save.isEnabled())
        shell.open_quick_report('2026-01')
        report = open_windows()[-1].current_view
        self.click(next(w for w in report.findChildren(QPushButton) if w.property('copyPayload')))
        effects.copy.assert_called_once_with('110')
        shell.open_history_export()
        export = open_windows()[-1].current_view
        self.click(export.findChild(QPushButton, 'export-submit'))
        effects.save_export.assert_called_once()
        artifact = effects.save_export.call_args.args[1]
        self.assertEqual(self.a, artifact.workbook['Про експорт']['B4'].value)
        self.assertEqual(123, artifact.workbook['Періоди']['B5'].value)
        self.assertEqual(110, artifact.workbook['Показники']['F5'].value)
        shell.open_history_export()
        export = open_windows()[-1].current_view
        self.choose(self.selector(shell), self.b)
        shell.open_dashboard_details('2026-01')
        self.assertIn('87.00', self.rendered(shell.details.widget))
        self.assertNotIn('123.00', self.rendered(shell.details.widget))
        effects.copy.reset_mock()
        self.click(next(w for w in report.findChildren(QPushButton) if w.property('copyPayload')))
        effects.copy.assert_not_called()
        effects.save_export.reset_mock()
        self.click(export.findChild(QPushButton, 'export-submit'))
        effects.save_export.assert_not_called()
        dialogs.show_error.assert_called()
        self.choose(self.selector(shell), self.a)
        shell.switch_tab('catalogue')
        tariffs: Any = shell.catalogue.view.pages['tariffs']
        self.click(tariffs.controls['shared'])
        self.assertIn(self.plan.name, self.rendered(tariffs.widget))

    def test_stale_retained_dashboard_action(self):
        shell, dialogs, _effects = self.shell()
        action = next(a for c in self.workflow.dashboard().cards for a in c.actions if a.key is ActionKey.SKIP)
        retained = self.find_button(shell.dashboard.widget, action.label)
        # Keep the previous rendered widget alive to exercise its retained command.
        previous = shell.dashboard._root.takeWidget()
        self.addCleanup(previous.close)
        self.choose(self.selector(shell), self.b)
        self.click(retained)
        dialogs.show_error.assert_called()

    def test_initial_absence_provider_bill_payment_and_stale_financial_forms(self):
        stream = add_stream(self.workflow, (MeasurementChannel('main', 'main', 'м³'),))
        identity = stream.stream.stream_id
        service = self.store.create_service(self.a, 'water', 'Absent meter', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', identity, 'main'), ('drainage', identity, 'main')))
        self.now = datetime(2026, 3, 21)
        form = self.workflow.period_form('2026-02')
        def submit_period(command):
            self.workflow.submit_period(command)
        period = QtPeriodForm(form, submit_period, lambda: None)
        self.addCleanup(period.close)
        for group in form.groups:
            for field in group.fields:
                if field.editable:
                    period._entries[field.key].setText('115')
        self.click(period._save)
        def submit_billed(command):
            self.workflow.submit_billed(command)
        billed = QtBilledForm(self.workflow.billed_form('2026-02', service.service_id), submit_billed, lambda: None)
        self.addCleanup(billed.close)
        billed._amount.setText('42')
        self.click(billed.findChild(QPushButton, 'billed-submit'))
        def submit_payment(command):
            self.workflow.submit_payment(command)
        payment = QtPaymentForm(self.workflow.payment_form('2026-02', service.service_id), submit_payment, lambda: None)
        self.addCleanup(payment.close)
        payment._options[PaymentAmountChoice.CUSTOM].setChecked(True)
        payment._custom.setText('42')
        self.click(payment.findChild(QPushButton, 'payment-submit'))
        self.assertEqual(Decimal('-186'), self.workflow.account_settlement(self.accounts[self.a].account_id).balance)
        self.assertEqual((), next(s for s in streams(self.workflow) if s.stream.stream_id == identity).episodes)
        shell, dialogs, _effects = self.shell()
        shell.open_billed_form('2026-02', service.service_id)
        stale = open_windows()[-1].current_view
        self.choose(self.selector(shell), self.b)
        self.click(stale.findChild(QPushButton, 'billed-submit'))
        dialogs.show_error.assert_called()

    def make_onboarding(self, workflow, on_complete, on_cancel):
        from qt_ui.onboarding import QtInitialConfiguration
        page = QtInitialConfiguration(workflow, on_complete, on_cancel)
        self.addCleanup(page.close)
        return page

    def set_checked(self, control):
        control.setChecked(True)
        self.app.processEvents()

    def observe_native_outputs(self, period):
        shell, _dialogs, effects = self.shell()
        self.click(shell.findChild(QPushButton, 'route-history'))
        self.click(shell.findChild(QPushButton, 'route-dashboard'))
        shell.open_dashboard_details(period)
        shell.open_quick_report(period)
        report = open_windows()[-1].current_view
        for button in report.findChildren(QPushButton):
            if button.property('copyPayload'):
                self.click(button)
        shell.open_history_export()
        export = open_windows()[-1].current_view
        self.click(export.findChild(QPushButton, 'export-submit'))
        return {'dashboard': self.rendered(shell.dashboard.widget), 'history': self.rendered(shell.history.widget), 'details': self.rendered(shell.details.widget), 'report': self.rendered(report), 'copied': [c.args[0] for c in effects.copy.call_args_list], 'artifact': effects.save_export.call_args.args[1]}
