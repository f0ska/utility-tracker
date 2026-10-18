import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QLabel, QPushButton, QTableWidget

from application.desktop_contract import RefreshTarget
from qt_ui.billing_forms import QtBilledForm, QtPaymentForm
from qt_ui.bootstrap import create_qt_application
from qt_ui.dashboard import QtDashboard
from qt_ui.details import QtDetails
from qt_ui.metering import QtMetering
from qt_ui.period_form import QtPeriodForm
from qt_ui.reporting_forms import QtQuickReport
from qt_ui.shell import QtShell
from tests.parity.dashboard_cases import RecordingDashboardCallbacks
from tests.parity.details_cases import RecordingDetailsCallbacks
from tests.parity.metering_cases import MeteringCases
from tests.qt_shell_conformance import RecordingDialogs


class QtMeteringConformanceTests(MeteringCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(['qt-metering-test'])

    def tearDown(self):
        for widget in self.application.topLevelWidgets():
            widget.close()
            widget.deleteLater()
        self.application.processEvents()

    @staticmethod
    def make_page(workflows, callback):
        return QtMetering(workflows, callback)

    def present(self, widget):
        widget.show()
        self.application.processEvents()

    def click(self, button):
        button.click()
        self.application.processEvents()

    @staticmethod
    def fill(entry, value):
        entry.setText(value)

    @staticmethod
    def text(widget):
        return widget.text()

    @staticmethod
    def check(control, value):
        control.setChecked(value)

    @staticmethod
    def enabled(control):
        return control.isEnabled()

    @staticmethod
    def select(combo, value):
        index = next((i for i in range(combo.count()) if combo.itemData(i) == value), -1)
        combo.setCurrentIndex(index)
        combo.activated.emit(index)

    def select_source(self, editor, component, value):
        self.select(editor.sources[component], value)

    @staticmethod
    def editor_widget(editor):
        return editor

    @staticmethod
    def period_widget(period):
        return period

    @staticmethod
    def make_period(model, callback):
        return QtPeriodForm(model, callback)

    @staticmethod
    def all_text(widget):
        labels = [label.text() for label in widget.findChildren(QLabel)]
        cells = [item.text() for table in widget.findChildren(QTableWidget)
                 for row in range(table.rowCount()) for column in range(table.columnCount())
                 if (item := table.item(row, column)) is not None]
        return '\n'.join(labels + cells)

    def render_details(self, screen):
        details = QtDetails(RecordingDetailsCallbacks())
        details.show(screen)
        self.present(details.widget)
        return details.widget

    def render_report(self, screen):
        report = QtQuickReport(screen, lambda _text: None)
        self.present(report)
        return report

    def test_actual_shell_navigation_refresh_and_stale_period_callback(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        dialogs = RecordingDialogs()
        shell = QtShell(self.workflows, dialogs)
        self.present(shell)
        self.click(shell.findChild(QPushButton, 'route-meters'))
        self.assertEqual(shell.current_route, 'meters')
        self.assertEqual(shell.meters.household_id, self.household)
        shell._apply_refreshes(frozenset({RefreshTarget.METERS}))
        self.assertEqual(shell.meters.household_id, self.household)
        shell.open_period_form()
        dialog = next(w for w in self.application.topLevelWidgets() if isinstance(w, QtPeriodForm) and w.isVisible())
        self.fill(dialog._entries['water.reading.main'], '1023')
        self.prepare(self.page.remove, {'main': '1012'})
        before = self.dump()
        self.click(dialog._save)
        self.assertFalse(dialog._save.isEnabled())
        self.assertEqual(dialog._entries['water.reading.main'].text(), '1023')
        self.assertEqual(self.dump(), before)
        self.assertEqual(dialogs.calls[-1][0], 'error')

    def submit_billed_control(self, model, submit):
        form = QtBilledForm(model, submit)
        self.present(form)
        self.fill(form._amount, '50')
        self.click(form.findChild(QPushButton, 'billed-submit'))

    def submit_payment_control(self, model, submit):
        from core.payments import PaymentAmountChoice
        form = QtPaymentForm(model, submit)
        self.present(form)
        form._options[PaymentAmountChoice.BILLED].setChecked(True)
        self.click(form.findChild(QPushButton, 'payment-submit'))

    def render_dashboard(self):
        dashboard = QtDashboard(self.workflows, RecordingDashboardCallbacks())
        dashboard.refresh()
        self.present(dashboard.widget)
        return dashboard.widget
