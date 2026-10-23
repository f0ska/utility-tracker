# pyright: reportMissingImports=false
# ruff: noqa: E402
import unittest
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Graphene, Gtk

from app_gtk import UtilityTrackerApp
from application.composition import DesktopApplication
from application.desktop_contract import RefreshTarget
from tests.gtk_dashboard_conformance import GtkRecordingDashboardCallbacks
from tests.parity.details_cases import RecordingDetailsCallbacks
from tests.parity.metering_cases import MeteringCases
from ui.billing_forms import GtkBilledForm, GtkPaymentForm
from ui.dashboard import GtkDashboard
from ui.details import GtkDetails
from ui.metering import GtkMetering, KeyDropDown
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

    def test_stream_actions_responsive_and_contained(self):
        import time
        window = Gtk.Window()
        self.windows.append(window)
        window.set_child(self.page.widget)
        for width in (450, 760):
            window.set_default_size(width, 700)
            window.present()
            for _ in range(30):
                self.drain()
                time.sleep(.005)
            area = self.page.create_stream.get_parent()
            horizontal = sum(control.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for control in (self.page.create_stream, self.page.bind)) + 6 <= area.get_width()
            previous_bottom = 0
            for control in (self.page.create_stream, self.page.bind):
                ok, rect = control.compute_bounds(area)
                self.assertTrue(ok)
                if horizontal:
                    self.assertEqual(0, rect.get_y())
                else:
                    self.assertGreaterEqual(rect.get_y(), previous_bottom)
                self.assertGreater(rect.get_height(), 0)
                self.assertGreater(control.get_child().get_width(), 0)
                self.assertGreaterEqual(rect.get_x(), 0)
                self.assertLessEqual(rect.get_x() + rect.get_width(), area.get_width() + 1)
                self.assertEqual(Gtk.Align.END, control.get_halign())
                previous_bottom = rect.get_y() + rect.get_height()

    def test_creation_field_action_rhythm_and_shared_surfaces(self):
        from tests.gtk_form_style_conformance import settle
        from ui.styles import install_application_styles
        window = self.windows[0]
        install_application_styles(window.get_display())
        for width in (450, 760):
            window.set_default_size(width, 700)
            settle()
            for entry, control in ((self.page.address, self.page.create_household),
                                   (self.page.supplier_name, self.page.create_supplier),
                                   (self.page.account_number, self.page.create_account)):
                ok, field = entry.get_parent().compute_bounds(window)
                self.assertTrue(ok)
                ok, area = control.get_parent().compute_bounds(window)
                self.assertTrue(ok)
                self.assertEqual(16, round(area.get_y() - field.get_y() - field.get_height()))
                ancestor = entry.get_parent()
                while ancestor is not None and not ancestor.has_css_class('main-content-card'):
                    ancestor = ancestor.get_parent()
                self.assertIsNotNone(ancestor)
            for control in (self.page.adopt_present, self.page.adopt_absent,
                            self.page.install, self.page.remove):
                self.assertFalse(control.get_visible())
            self.assertFalse(self.page.install.get_parent().get_visible())

    def test_service_choice_caption_is_not_duplicated(self):
        captions = [widget for widget in descendants(self.page.widget)
                    if isinstance(widget, Gtk.Label)
                    and widget.get_text() == 'Шаблон послуги / налаштування зв’язків']
        self.assertEqual(1, len(captions))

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
        for owner in [self.page] + self.page.dialogs:
            error = owner.error
            if error.get_text():
                self.assertTrue(error.get_visible())
                self.assertTrue(error.get_wrap())
                self.assertTrue(error.has_css_class('form-error'))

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
        combo.set_selected_key(value or '')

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

    def test_editor_save_style_matches_operation_role(self):
        self.setup_controls()
        self.click(self.page.bind)
        binding = self.page.dialogs[-1]
        self.assertTrue(binding.save.has_css_class('btn-primary'))
        self.assertFalse(binding.save.has_css_class('btn-danger'))
        binding.window.destroy()
        for control, value, role in (
            (self.page.adopt_present, '1000', 'btn-primary'),
            (self.page.remove, '1012', 'btn-danger'),
            (self.page.install, '50', 'btn-primary'),
        ):
            with self.subTest(role=role, value=value):
                self.click(control)
                editor = self.page.dialogs[-1]
                has_role = editor.save.has_css_class(role)
                other_role = 'btn-primary' if role == 'btn-danger' else 'btn-danger'
                has_other_role = editor.save.has_css_class(other_role)
                editor.entries['main'].set_text(value)
                self.click(editor.save)
                self.assertEqual('', editor.error.get_text())
                self.assertTrue(has_role)
                self.assertFalse(has_other_role)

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
        dashboard = GtkDashboard(self.workflows, GtkRecordingDashboardCallbacks())
        dashboard.refresh()
        self.present(dashboard.widget)
        return dashboard.widget


    def test_realized_legacy_loader_and_both_editor_feedback(self):
        import os
        import subprocess
        import time
        from pathlib import Path

        from gi.repository import Gdk, GdkX11

        from ui.styles import install_application_styles
        install_application_styles(Gdk.Display.get_default())
        def settle():
            for _ in range(12):
                self.drain()
                time.sleep(.005)
        def rejected(owner, submit):
            for _ in range(2):
                scroll = owner.widget if owner is self.page else owner.window.get_child()
                adjustment = scroll.get_vadjustment()
                adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                self.click(submit)
                settle()
                self.assertTrue(owner.error.get_visible())
                self.assertTrue(owner.error.get_wrap())
                self.assertIs(owner.error.get_root().get_focus(), owner.error)
                self.assertTrue(owner.error.has_css_class('form-error'))
                ok, point = owner.error.compute_point(scroll, Graphene.Point())
                self.assertTrue(ok)
                self.assertGreaterEqual(point.y, 0)
                self.assertLessEqual(point.y + owner.error.get_height(), scroll.get_height())
        rejected(self.page, self.page.bind)
        self.setup_controls()
        self.click(self.page.bind)
        binding = self.page.dialogs[-1]
        first = next(iter(binding.sources))
        self.select_source(binding, first, None)
        binding.payment.set_selected_key('')
        binding.submission.set_selected_key('')
        rejected(binding, binding.save)
        self.assertEqual('', binding.payment.get_selected_key())
        self.assertEqual('', binding.submission.get_selected_key())
        self.assertEqual('', binding.sources[first].get_selected_key())
        capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
        if capture:
            xid = GdkX11.X11Surface.get_xid(binding.window.get_surface())
            subprocess.run(['import', '-window', str(xid), str(Path(capture) / 'legacy-binding-error.png')], check=True)
        binding.window.destroy()
        self.click(self.page.adopt_present)
        preparation = self.page.dialogs[-1]
        preparation.entries['main'].set_text('invalid')
        rejected(preparation, preparation.save)
        self.assertEqual('invalid', preparation.entries['main'].get_text())
        if capture:
            xid = GdkX11.X11Surface.get_xid(preparation.window.get_surface())
            subprocess.run(['import', '-window', str(xid), str(Path(capture) / 'legacy-preparation-error.png')], check=True)


class KeyDropDownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def test_selection_callback_can_repopulate_identical_or_reordered_choices(self):
        for replacement in ([('a', 'A'), ('b', 'B')], [('b', 'B'), ('a', 'A')]):
            with self.subTest(replacement=replacement):
                control = KeyDropDown()
                control.replace_choices([('a', 'A'), ('b', 'B')])
                selected = 'a'
                selections = []

                def repopulate(widget, _pspec):
                    nonlocal selected
                    key = widget.get_selected_key()
                    if key == selected:
                        return
                    selected = key
                    selections.append(key)
                    # Bound a regression instead of letting repeated native
                    # notifications hang the conformance suite indefinitely.
                    if len(selections) < 4:
                        widget.replace_choices(replacement, selected)

                control.connect('notify::selected', repopulate)
                control.set_selected_key('b')
                self.assertEqual(selections, ['b'])
                self.assertEqual(control.get_selected_key(), 'b')

    def test_opaque_keys_duplicate_captions_and_native_selection(self):
        control = KeyDropDown()
        control.replace_choices([('key:/one', 'Same'), ('key:/two', 'Same')])
        self.assertIsInstance(control, Gtk.DropDown)
        self.assertTrue(control.set_selected_key('key:/two'))
        self.assertEqual(control.get_selected(), 1)
        self.assertEqual(control.get_selected_key(), 'key:/two')
        control.set_selected(0)
        self.assertEqual(control.get_selected_key(), 'key:/one')
        self.assertFalse(control.set_selected_key('missing'))
        self.assertEqual(control.get_selected_key(), 'key:/one')

    def test_replacement_retains_key_and_handles_missing_or_empty_choices(self):
        control = KeyDropDown()
        control.replace_choices([('a', 'A'), ('b', 'B')], 'b')
        control.replace_choices([('b', 'Renamed'), ('a', 'A')])
        self.assertEqual(control.get_selected_key(), 'b')
        self.assertEqual(control.get_selected(), 0)
        control.replace_choices([('a', 'A'), ('b', 'B')], 'a')
        self.assertEqual(control.get_selected_key(), 'a')
        control.replace_choices([('b', 'B')])
        self.assertEqual(control.get_selected_key(), 'b')
        control.replace_choices([('a', 'A'), ('b', 'B')], 'missing')
        self.assertEqual(control.get_selected_key(), 'a')
        control.replace_choices([])
        self.assertEqual(control.get_selected(), Gtk.INVALID_LIST_POSITION)
        self.assertIsNone(control.get_selected_key())

    def test_empty_account_key_is_a_real_choice_and_survives_reordering(self):
        control = KeyDropDown()
        control.replace_choices([('account', 'Account'), ('', 'Не задано')], '')
        self.assertEqual(control.get_selected(), 1)
        self.assertEqual(control.get_selected_key(), '')
        control.replace_choices([('', 'Не задано'), ('account', 'Account')])
        self.assertEqual(control.get_selected_key(), '')
        control.set_selected(Gtk.INVALID_LIST_POSITION)
        self.assertIsNone(control.get_selected_key())


class FormPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def test_empty_choice_restores_native_control_and_optional_blank_key(self):
        from ui.form_style import choice
        control = KeyDropDown()
        wrapper = choice(control, 'Немає сумісних джерел')
        hint = control.get_next_sibling()
        self.assertFalse(control.get_visible())
        self.assertTrue(hint.get_visible())
        self.assertIsNone(control.get_selected_key())
        control.replace_choices([('', 'Не задано'), ('opaque', 'Однаковий'), ('second', 'Однаковий')], '')
        self.assertTrue(control.get_visible())
        self.assertFalse(hint.get_visible())
        self.assertEqual('', control.get_selected_key())
        control.set_selected_key('second')
        self.assertEqual('second', control.get_selected_key())
        control.replace_choices([])
        self.assertFalse(control.get_visible())
        self.assertTrue(hint.get_visible())
        self.assertIs(control.get_parent(), wrapper)

    def test_repeated_invalid_submit_reveals_feedback_and_retains_inputs(self):
        import time

        from ui.households import HouseholdEditor
        editor = HouseholdEditor('Fixture validation', lambda: None)
        self.addCleanup(editor.window.destroy)
        entry = editor.entry('name', 'Назва', 'Збережене введення')
        for number in range(35):
            editor.entry(number, f'Поле {number}', number)
        def invalid():
            raise ValueError('Перевірте введені дані')
        save = editor.action('Перевірити', invalid)
        editor.window.present()
        def frames():
            for _ in range(15):
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(.005)
        frames()
        scroll = editor.window.get_child()
        adjustment = scroll.get_vadjustment()
        for _ in range(2):
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            save.emit('clicked')
            frames()
            self.assertTrue(editor.error.get_visible())
            self.assertTrue(editor.error.get_wrap())
            self.assertIs(editor.window.get_focus(), editor.error)
            self.assertTrue(editor.error.has_css_class('form-error'))
            ok, point = editor.error.compute_point(scroll, Graphene.Point())
            self.assertTrue(ok)
            self.assertGreaterEqual(point.y, 0)
            self.assertLessEqual(point.y + editor.error.get_height(), scroll.get_height())
            self.assertEqual('Збережене введення', entry.get_text())
            self.assertTrue(editor.window.get_visible())
        editor.error.set_text('')
        frames()
        self.assertFalse(editor.error.get_visible())
