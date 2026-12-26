"""Independent runtime accounting of the accepted GTK form family population.

Use real route/callback fixtures, then inspect constructed widget trees rather
than inferring adoption from production imports or helper calls.
"""
# pyright: reportMissingImports=false
# ruff: noqa: E402
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk

# Each route retains the existing independent payload and lifecycle assertions.
ROUTES = {
    'F01': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_native_period_validation_recovery']),
    'F02': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_native_financial_validation_recovery']),
    'F03': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_account_assignment_old_account_payment_adjustment_reversals', 'test_native_financial_validation_recovery']),
    'F04': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_embedded_accounts_tariffs_have_one_scroll_owner_and_transient_editors']),
    'F05': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_plan_copy_preview_save_only_and_correct_all']),
    'F06': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_duplicate_service_stream_binding_install_remove_and_history']),
    'F07': ('gtk_household_provider_gap_conformance.GtkHouseholdProviderGapTests', ['test_meters_opens_pending_final_month_before_separate_gap_installation']),
    'F08': ('gtk_household_first_run_conformance.GtkHouseholdFirstRunTests', ['test_first_household_from_empty_database_to_readings_and_payment']),
    'F09': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_services_disable_gap_resume_and_shared_stream_continuity', 'test_mixed_resume_controls_submit_only_dormant_stream', 'test_realized_form_routes_geometry_and_dynamic_surfaces']),
    'F10': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_account_assignment_old_account_payment_adjustment_reversals']),
    'F11': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_plan_copy_preview_save_only_and_correct_all', 'test_retained_configuration_and_meter_forms_reject_selection_change']),
    'F12': ('gtk_household_conformance.GtkHouseholdConformanceTests', ['test_duplicate_service_stream_binding_install_remove_and_history']),
    'F13': ('gtk_reporting_forms_conformance.GtkReportingFormsConformanceTests', ['test_export_defaults_and_submission_preserve_selected_periods', 'test_export_renders_copy_and_cancel_callback', 'test_production_export_initial_geometry']),
}

from tests.gtk_x11 import window_xid


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


def presentation_observations(case, window):
    """Observe real modal headings and native surface topology across schemes."""
    from gi.repository import Gdk

    from tests.gtk_layout_polish_conformance import (
        bounds,
        capture,
        image_colors,
        settle,
    )

    manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
    original_scheme = manager.get_color_scheme()
    original_size = window.get_default_size()
    records = []
    try:
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            for width in (450, 760):
                window.set_default_size(width, original_size[1])
                settle()
                nodes = [node for node in descendants(window) if node.get_mapped()]
                headings = [node for node in nodes if hasattr(node, 'commands')]
                if not headings:
                    continue  # Native confirmation/headerbar windows are not form headings.
                image = capture(window, f'form-presentation-{window.get_title()}-{int(scheme)}-{width}'.replace('/', '-'))
                for heading in headings:
                    title = heading.title
                    x, y, w, h = map(round, bounds(title, window))
                    case.assertEqual(0, title.get_xalign())
                    case.assertEqual(bounds(heading, window)[0], bounds(title, window)[0])
                    case.assertGreater(w, 0)
                    case.assertLessEqual(x + w, window.get_width())
                    if 0 <= y and y + h <= image.height:
                        colors = image_colors(image.crop((x, y, x + w, y + h)))
                        case.assertTrue({(41, 53, 67), (225, 230, 237)} & colors)
                cards = [node for node in nodes if node.has_css_class('main-content-card')]
                for card in cards:
                    x, y, w, h = map(round, bounds(card, window))
                    child = card.get_first_child()
                    while child is not None and not child.should_layout():
                        child = child.get_next_sibling()
                    case.assertIsNotNone(child)
                    cx, cy, _, _ = bounds(child, window)
                    case.assertEqual((21, 21), (round(cx - x), round(cy - y)))
                    if 0 <= y and y + h <= image.height:
                        case.assertNotEqual(image.getpixel((x + w // 2, y)), image.getpixel((x + w // 2, y + 10)))
                native = [node for node in nodes if isinstance(node, Gtk.ListBox)]
                for node in native:
                    if isinstance(node.get_parent().get_parent(), Adw.PreferencesGroup):
                        case.assertEqual((0, 0), (node.get_width(), node.get_height()))
                records.append({'scheme': int(scheme), 'requested_width': width,
                                'width': window.get_width(),
                                'headings': [node.title.get_text() for node in headings],
                                'cards': len(cards),
                                'native_lists': [(node.get_width(), node.get_height()) for node in native]})
    finally:
        manager.set_color_scheme(original_scheme)
        window.set_default_size(*original_size)
        settle()
    return records


def initial_modal_geometry(case, window):
    """Observe production allocation before changing focus, size or adjustment."""
    scrolls = [node for node in descendants(window)
               if isinstance(node, Gtk.ScrolledWindow) and node.has_css_class('feature-form')]
    if not scrolls:
        return []
    from gtk_ui.dialogs import ModalWindow
    if not isinstance(window, ModalWindow):
        return []
    parent = window.get_transient_for()
    while parent is not None and parent.get_transient_for() is not None:
        parent = parent.get_transient_for()
    if parent is not None and parent.get_width() > 1 and parent.get_height() > 1:
        max_width, max_height = parent.get_width() - 48, parent.get_height() - 48
    else:
        max_width, max_height = 976, 652
    records = []
    for scroll in scrolls:
        child = scroll.get_child()
        natural = child.measure(Gtk.Orientation.VERTICAL, child.get_width())[1]
        adjustment = scroll.get_vadjustment()
        fields = [node for node in descendants(scroll) if isinstance(node, (Gtk.Entry, Gtk.DropDown, Gtk.CheckButton)) and node.get_mapped()]
        if not fields:
            continue
        def visible(control):
            ok, rect = control.compute_bounds(scroll)
            return bool(ok and rect.get_height() > 0 and rect.get_y() >= -2
                        and rect.get_y() + rect.get_height() <= scroll.get_height() + 2)
        record = {'title': window.get_title(), 'default': list(window.get_default_size()),
                  'window': [window.get_width(), window.get_height()],
                  'viewport': [scroll.get_width(), scroll.get_height()], 'natural_height': natural,
                  'adjustment': [adjustment.get_lower(), adjustment.get_upper(), adjustment.get_page_size(), adjustment.get_value()],
                  'first_visible': visible(fields[0])}
        ok, first_bounds = fields[0].compute_bounds(scroll)
        record['first_bounds'] = [first_bounds.get_x(), first_bounds.get_y(), first_bounds.get_width(), first_bounds.get_height()] if ok else None
        records.append(record)
        case.assertGreater(scroll.get_height(), 0, record)
        case.assertLessEqual(window.get_width(), max_width, record)
        case.assertLessEqual(window.get_height(), max_height, record)
        case.assertAlmostEqual(scroll.get_height(), min(max_height, natural), delta=2, msg=record)
        case.assertTrue(record['first_visible'], record)
        actions = [
            node for node in descendants(scroll)
            if isinstance(node, (Gtk.Button, Gtk.MenuButton))
            and node.get_parent().has_css_class('form-actions')
            and node.is_visible()
        ]

        def assert_action_visible(button):
            if visible(button):
                return
            ok, bounds = button.compute_bounds(scroll)
            case.fail({
                **record,
                'action': button.get_label(),
                'action_visible': button.get_visible(),
                'action_effectively_visible': button.is_visible(),
                'action_mapped': button.get_mapped(),
                'action_sensitive': button.is_sensitive(),
                'action_bounds': [bounds.get_x(), bounds.get_y(), bounds.get_width(), bounds.get_height()] if ok else None,
                'adjustment': [adjustment.get_lower(), adjustment.get_upper(), adjustment.get_page_size(), adjustment.get_value()],
            })

        if natural <= scroll.get_height():
            for button in actions:
                assert_action_visible(button)
        capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
        if capture:
            import subprocess

            xid = window_xid(window)
            subprocess.run(['import', '-window', str(xid), str(Path(capture, 'initial-' + str(window.get_title()).replace('/', '-') + '.png'))], check=True)
        if natural > scroll.get_height() + 2:
            case.assertGreater(adjustment.get_upper(), adjustment.get_page_size(), record)
            original_value = adjustment.get_value()
            raw = [field.get_text() for field in fields if isinstance(field, Gtk.Entry)]
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            for _ in range(15):
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(.005)
            try:
                for button in actions:
                    assert_action_visible(button)
                case.assertEqual(raw, [field.get_text() for field in fields if isinstance(field, Gtk.Entry)])
            finally:
                adjustment.set_value(original_value)
    return records


class GtkFormStandardizationConformanceTests(unittest.TestCase):
    def test_all_families_through_real_routes(self):
        from gi.repository import Gdk

        from gtk_ui.styles import install_application_styles

        Gtk.init()
        Adw.init()
        install_application_styles(Gdk.Display.get_default())
        records = {}
        original_present = Gtk.Window.present
        for family, (fixture, methods) in ROUTES.items():
            record = {'violations': [], 'routes': methods, 'windows': 0, 'classic_entries': 0, 'groups': 0, 'actions': 0, 'geometry': [], 'fields': [], 'action_order': [], 'action_rectangles': [], 'semantic_colors': [], 'initial': []}
            presentation_seen = set()

            def observe(window):
                opening = not window.get_mapped()
                original_present(window)
                for _ in range(35):
                    while GLib.MainContext.default().iteration(False):
                        pass
                    time.sleep(.005)
                if opening:
                    try:
                        record['initial'].extend(initial_modal_geometry(self, window))
                    except AssertionError as error:
                        record['violations'].append(str(error))
                nodes = list(descendants(window))
                rows = [node for node in nodes if isinstance(node, Gtk.Entry)]
                groups = [node for node in nodes if isinstance(node, Adw.PreferencesGroup)]
                record['windows'] += 1
                record['classic_entries'] += len(rows)
                record['groups'] += len(groups)
                record['fields'].extend([[row.get_parent().get_first_child().get_text(), row.get_text()] for row in rows])
                for row in rows:
                    self.assertTrue(row.get_parent().get_first_child().get_text(), family)
                    if row.get_mapped():
                        self.assertGreater(row.get_width(), 0, family)
                        self.assertLessEqual(row.get_width(), window.get_width(), family)
                for node in nodes:
                    if node.has_css_class('form-actions'):
                        buttons = [child for child in descendants(node)
                                   if isinstance(child, (Gtk.Button, Gtk.MenuButton))]
                        record['actions'] += len(buttons)
                        record['action_order'].append([button.get_label() for button in buttons])
                        for button in buttons:
                            if button.get_mapped():
                                ok, rect = button.compute_bounds(node)
                                self.assertTrue(ok, family)
                                self.assertGreater(rect.get_height(), 0, family)
                                record['action_rectangles'].append([button.get_label(), rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()])
                                record['semantic_colors'].append([button.get_label(), button.get_color().to_string()])
                                self.assertGreaterEqual(rect.get_x(), -1, family)
                                self.assertLessEqual(rect.get_x() + rect.get_width(), node.get_width() + 1, family)
                        if not getattr(node, 'inline', False):
                            # The layout owns end alignment; child alignment flags do not.
                            rows_by_y = {}
                            for button in buttons:
                                if button.get_parent() is node and button.get_mapped():
                                    ok, rect = button.compute_bounds(node)
                                    self.assertTrue(ok, family)
                                    rows_by_y.setdefault(rect.get_y(), []).append(rect)
                            for row_rects in rows_by_y.values():
                                row_rects.sort(key=lambda rect: rect.get_x())
                                self.assertLessEqual(abs(max(rect.get_x() + rect.get_width() for rect in row_rects) - node.get_width()), 1, family)
                                for first, second in zip(row_rects, row_rects[1:]):
                                    self.assertEqual(6, second.get_x() - first.get_x() - first.get_width(), family)
                record['geometry'].append([window.get_width(), window.get_height(), len(rows), len(groups)])
                presentation_key = (window.get_title(), tuple(node.title.get_text() for node in nodes if hasattr(node, 'commands')),
                                    len(rows), len(groups))
                # Live shell destinations have their own exact-content-width
                # matrix; this observer owns form/modal embeddings only.
                shell = any(node.has_css_class('sidebar-button') for node in nodes)
                if not shell and presentation_key not in presentation_seen:
                    presentation_seen.add(presentation_key)
                    record.setdefault('presentation', []).extend(presentation_observations(self, window))

            suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName('tests.' + fixture + '.' + method) for method in methods)
            result = unittest.TestResult()
            with patch.object(Gtk.Window, 'present', observe):
                suite.run(result)
            self.assertEqual([], result.errors, family)
            self.assertEqual([], result.failures, family)
            self.assertEqual([], result.skipped, family)
            # A fixture may construct its page without presenting it; observed
            # native destinations must still be explicit for every family.
            self.assertGreater(record['windows'], 0, family)
            self.assertGreater(record['groups'], 0, family)
            # Export consists of choices; every other family has editable rows.
            if family != 'F13':
                self.assertGreater(record['classic_entries'], 0, family)
            records[family] = record
        self.assertEqual({f'F{i:02}' for i in range(1, 14)}, set(records))
        capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
        if capture:
            Path(capture, 'form-family-runtime-matrix.json').write_text(json.dumps(records, indent=2))
        violations = {key: value['violations'] for key, value in records.items() if value['violations']}
        self.assertFalse(violations, json.dumps(violations, ensure_ascii=False, indent=2))

    def test_real_readonly_and_settings_routes_render_semantic_actions(self):
        import io
        import subprocess

        from gi.repository import Gdk
        from PIL import Image

        from gtk_ui.dashboard import GtkDashboard
        from gtk_ui.history import GtkHistory
        from gtk_ui.period_form import GtkPeriodForm
        from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport
        from gtk_ui.styles import install_application_styles
        from gtk_ui.views import GtkPage
        from presentation.households.accounts import HouseholdAccountScreen
        from tests.gtk_dashboard_conformance import GtkRecordingDashboardCallbacks
        from tests.gtk_form_style_conformance import settle
        from tests.gtk_household_conformance import GtkHouseholdConformanceTests
        from tests.parity.dashboard_cases import (
            StubDashboardWorkflow,
            maximal_dashboard_screen,
        )
        from tests.parity.history_cases import (
            RecordingHistoryCallbacks,
            StubHistoryWorkflow,
            maximal_history_screen,
        )
        from tests.parity.period_form_cases import period_form
        from tests.parity.reporting_cases import export_form, quick_report_screen

        Gtk.init()
        Adw.init()
        display = Gdk.Display.get_default()
        install_application_styles(display)
        manager = Adw.StyleManager.get_for_display(display)
        original = manager.get_color_scheme()
        gray = Gtk.CssProvider()
        gray.load_from_string(''.join('@define-color ' + name + ' #777777;'
                                     for name in ('theme_selected_bg_color', 'theme_selected_fg_color',
                                                  'accent_color', 'accent_bg_color', 'error_color',
                                                  'destructive_color', 'destructive_bg_color')))
        Gtk.StyleContext.add_provider_for_display(display, gray, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        fixture = GtkHouseholdConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        accounts = HouseholdAccountScreen(fixture.workflow, GtkPage(), lambda: None, back=lambda: None)
        accounts.show(fixture.workflow.context, fixture.accounts[fixture.a].account_id)
        dashboard = GtkDashboard(StubDashboardWorkflow(maximal_dashboard_screen()), GtkRecordingDashboardCallbacks())
        history = GtkHistory(StubHistoryWorkflow(maximal_history_screen()), RecordingHistoryCallbacks())
        for adapter in (accounts, dashboard, history):
            adapter.refresh()
        routes = [('accounts', accounts.view), ('dashboard', dashboard), ('history', history),
                  ('period', GtkPeriodForm(period_form(), lambda command: None, lambda: None)),
                  ('export', GtkExportForm(export_form(), lambda command: None, lambda: None)),
                  ('report', GtkQuickReport(quick_report_screen(), lambda text: None))]
        try:
            for name, adapter in routes:
                window = Gtk.Window(default_width=1024, default_height=700)
                window.set_child(adapter.widget)
                try:
                    for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
                        manager.set_color_scheme(scheme)
                        window.present()
                        settle()
                        for backdrop in (False, True):
                            controls = [node for node in descendants(window)
                                        if isinstance(node, Gtk.Button) and node.get_mapped()
                                        and any(node.has_css_class('btn-' + role) for role in ('primary', 'secondary', 'danger', 'warning', 'success'))]
                            overflow_buttons = [
                                node.get_first_child() for node in descendants(window)
                                if isinstance(node, Gtk.MenuButton)
                                and node.get_mapped() and node.get_tooltip_text() == 'Дії картки'
                            ]
                            controls.extend(overflow_buttons)
                            self.assertTrue(controls, name)
                            for button in controls:
                                if backdrop:
                                    button.set_state_flags(Gtk.StateFlags.BACKDROP, False)
                                else:
                                    button.unset_state_flags(Gtk.StateFlags.BACKDROP)
                            settle()
                            raw = subprocess.check_output(['import', '-window', str(window_xid(window)), 'png:-'])
                            image = Image.open(io.BytesIO(raw)).convert('RGB')
                            observed = 0
                            observed_overflow = 0
                            for button in controls:
                                _, rect = button.compute_bounds(window)
                                x, y, width, height = map(round, (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
                                overflow = button in overflow_buttons
                                if y < 0 or y + height > image.height or (width < 45 and not overflow):
                                    continue
                                observed += 1
                                self.assertGreaterEqual(height, 38, (name, button.get_label()))
                                interior = image.getpixel((x + width // 2, y + 5))
                                corner = image.getpixel((x, y))
                                self.assertNotEqual(interior, corner, (name, button.get_label()))
                                if button.has_css_class('btn-primary') and button.get_sensitive():
                                    self.assertEqual((82, 118, 155) if scheme == Adw.ColorScheme.FORCE_LIGHT else (70, 103, 137), interior, (name, button.get_label()))
                                if overflow:
                                    observed_overflow += 1
                                    expected = (237, 240, 243) if scheme == Adw.ColorScheme.FORCE_LIGHT else (40, 59, 80)
                                    self.assertEqual(expected, interior)
                            self.assertGreater(observed, 0, name)
                            if name == 'dashboard':
                                self.assertGreater(observed_overflow, 0)
                            capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
                            if capture:
                                image.save(str(Path(capture, f'c7-route-{name}-{scheme}-{backdrop}.png')))
                finally:
                    window.destroy()
        finally:
            manager.set_color_scheme(original)
            Gtk.StyleContext.remove_provider_for_display(display, gray)

    def test_real_financial_and_household_modals_at_both_widths(self):
        import subprocess

        from gtk_ui.billing_forms import GtkBilledForm
        from gtk_ui.views import GtkEditor
        from tests.gtk_form_style_conformance import settle
        from tests.parity.billing_form_cases import billed_form

        Gtk.init()
        for width in (450, 760):
            household = GtkEditor('Налаштування послуги', lambda: None)
            household.entry('name', 'Назва', ' 123,45 ')
            household.action('Зберегти налаштування', lambda: None)
            financial = GtkBilledForm(billed_form(), lambda command: None, lambda: None)
            financial_window = Gtk.Window()
            financial_window.set_child(financial.widget)
            for name, window in (('financial', financial_window), ('household', household.window)):
                try:
                    window.present()
                    settle()
                    window.set_default_size(width, 500)
                    settle()
                    self.assertEqual(width, window.get_width())
                    for node in descendants(window):
                        if node.get_mapped() and isinstance(node, (Gtk.Entry, Gtk.Button)):
                            ok, bounds = node.compute_bounds(window)
                            self.assertTrue(ok)
                            self.assertGreater(bounds.get_height(), 0)
                            self.assertGreaterEqual(bounds.get_x(), 0)
                            self.assertLessEqual(bounds.get_x() + bounds.get_width(), width + 1)
                    capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
                    if capture:
                        xid = window_xid(window)
                        subprocess.run(['import', '-window', str(xid), str(Path(capture, f'{name}-{width}.png'))], check=True)
                finally:
                    window.destroy()
