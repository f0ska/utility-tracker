# pyright: reportMissingImports=false
# ruff: noqa: E402
import unittest
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from app_gtk import UtilityTrackerApp
from application.composition import DesktopApplication
from application.desktop_contract import RefreshTarget
from tests.parity.dashboard_cases import RecordingDashboardCallbacks
from tests.parity.details_cases import RecordingDetailsCallbacks
from tests.parity.metering_cases import MeteringCases
from ui.billing_forms import GtkBilledForm, GtkPaymentForm
from ui.dashboard import GtkDashboard
from ui.details import GtkDetails
from ui.metering import GtkMetering
from ui.period_form import GtkPeriodForm
from ui.reporting_forms import GtkQuickReport


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


class GtkMeteringConformanceTests(MeteringCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.windows = []
        super().setUp()

    def tearDown(self):
        for editor in self.page.dialogs:
            editor.window.destroy()
        for window in self.windows:
            window.destroy()
        self.drain()

    @staticmethod
    def drain():
        while GLib.MainContext.default().iteration(False):
            pass

    @staticmethod
    def make_page(workflows, callback):
        return GtkMetering(workflows, callback)

    def present(self, widget):
        window = Gtk.Window()
        window.set_child(widget)
        self.windows.append(window)
        window.present()
        self.drain()

    def click(self, button):
        button.emit('clicked')
        self.drain()

    @staticmethod
    def fill(entry, value):
        entry.set_text(value)

    @staticmethod
    def text(widget):
        return widget.get_text()

    @staticmethod
    def check(control, value):
        control.set_active(value)

    @staticmethod
    def enabled(control):
        return control.get_sensitive()

    @staticmethod
    def select(combo, value):
        combo.set_active_id(value or '')

    def select_source(self, editor, component, value):
        key = next((k for k, source in editor.source_values[component].items() if source == value), '')
        self.select(editor.sources[component], key)

    @staticmethod
    def editor_widget(editor):
        return editor.widget

    @staticmethod
    def period_widget(period):
        return period.widget

    @staticmethod
    def make_period(model, callback):
        return GtkPeriodForm(model, callback, lambda: None)

    @staticmethod
    def all_text(widget):
        return '\n'.join(child.get_text() for child in descendants(widget) if isinstance(child, Gtk.Label))

    def render_details(self, screen):
        details = GtkDetails(RecordingDetailsCallbacks())
        details.show(screen)
        self.present(details.widget)
        return details.widget

    def render_report(self, screen):
        report = GtkQuickReport(screen, lambda _text: None)
        self.present(report.widget)
        return report.widget

    def test_actual_shell_navigation_refresh_and_stale_period_callback(self):
        self.setup_controls()
        self.prepare(self.page.adopt_present, {'main': '1000'})
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            shell = UtilityTrackerApp(DesktopApplication(self.workflows))
        shell.win = Gtk.Window()
        self.windows.append(shell.win)
        # Only unchanged accounts construction is isolated, per accepted V8-shell.
        with patch.object(shell, 'build_accounts_view', lambda: None):
            shell.build_ui()
        shell.win.present()
        self.click(shell.btn_meters)
        self.assertEqual(shell.active_tab, 'meters')
        self.assertEqual(shell.meters.household_id, self.household)
        shell._apply_refreshes(frozenset({RefreshTarget.METERS}))
        self.assertEqual(shell.meters.household_id, self.household)
        errors = []
        shell.show_error_dialog = lambda title, msg, transient_for=None: errors.append((title, msg))
        shell.show_readings_entry_dialog()
        self.drain()
        dialog = next(w for w in Gtk.Window.list_toplevels()  # type: ignore[reportAttributeAccessIssue]
                          if w.get_title() == 'Зареєструвати показники')
        self.windows.append(dialog)
        save = next(w for w in descendants(dialog) if isinstance(w, Gtk.Button) and w.get_label() == 'Зберегти')
        self.prepare(self.page.remove, {'main': '1012'})
        before = self.dump()
        self.click(save)
        self.assertFalse(save.get_sensitive())
        self.assertTrue(errors)
        self.assertEqual(self.dump(), before)

    def submit_billed_control(self, model, submit):
        form = GtkBilledForm(model, submit, lambda: None)
        self.present(form.widget)
        self.fill(form._entry, '50')
        self.click(next(w for w in descendants(form.widget) if isinstance(w, Gtk.Button) and w.get_label() == 'Зберегти'))

    def submit_payment_control(self, model, submit):
        from core.payments import PaymentAmountChoice
        form = GtkPaymentForm(model, submit, lambda: None)
        self.present(form.widget)
        form._option_buttons[PaymentAmountChoice.BILLED].set_active(True)
        self.click(next(w for w in descendants(form.widget) if isinstance(w, Gtk.Button) and w.get_label() == 'Підтвердити оплату'))

    def render_dashboard(self):
        dashboard = GtkDashboard(self.workflows, RecordingDashboardCallbacks())
        dashboard.refresh()
        self.present(dashboard.widget)
        return dashboard.widget
