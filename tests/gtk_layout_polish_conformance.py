"""Production metering geometry and dashboard keyboard-focus pixel evidence."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
import io
import os
import subprocess
import unittest
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GdkX11, Gtk
from PIL import Image

from app_gtk import UtilityTrackerApp
from application.composition import DesktopApplication
from tests import gtk_metering_conformance
from tests.gtk_dashboard_conformance import GtkRecordingDashboardCallbacks
from tests.gtk_form_style_conformance import settle
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)
from ui.dashboard import GtkDashboard
from ui.styles import install_application_styles


def descendants(node):
    yield node
    child = node.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


def capture(window, name):
    raw = subprocess.check_output(['import', '-window', str(GdkX11.X11Surface.get_xid(window.get_surface())), 'png:-'])
    result = Image.open(io.BytesIO(raw)).convert('RGB')
    directory = os.environ.get('GTK_FORM_RENDER_DIR')
    if directory:
        result.save(os.path.join(directory, name + '.png'))
    return result


class ExactStackLayout(Gtk.LayoutManager):
    def __init__(self, stack):
        super().__init__()
        self.stack = stack
        self.target = 760

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return self.target, self.target, -1, -1
        return self.stack.measure(orientation, self.target)

    def do_allocate(self, widget, width, height, baseline):
        assert width >= self.target, (width, self.target)
        self.stack.allocate(self.target, height, baseline, None)


def exact_stack_host(app):
    stack = app.stack
    parent = stack.get_parent()
    previous = stack.get_prev_sibling()
    parent.remove(stack)
    host = Gtk.Box(hexpand=True, vexpand=True)
    parent.insert_child_after(host, previous)
    host.append(stack)
    host.set_layout_manager(ExactStackLayout(stack))
    app._test_host = host
    app.win.set_default_size(1200, 900)


def allocate_stack(test, app, target):
    host = app._test_host
    host.get_layout_manager().target = target
    host.queue_resize()
    app.win.present()
    settle()
    test.assertTrue(host.get_mapped())
    test.assertTrue(app.stack.get_mapped())
    test.assertEqual(target, app.stack.get_width())
    for node in (app.stack, app.stack.get_visible_child()):
        ok, rect = node.compute_bounds(app.win)
        test.assertTrue(ok)
        test.assertEqual(target, rect.get_width())
    return {name: bounds(node, app.win) for name, node in
            [('shell', app.win), ('host', host), ('stack', app.stack),
             ('page', app.stack.get_visible_child())]}


def bounds(node, relative):
    ok, rect = node.compute_bounds(relative)
    assert ok
    return (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height())


class GtkLayoutPolishConformanceTests(unittest.TestCase):
    def setUp(self):
        Gtk.init()
        install_application_styles(Gdk.Display.get_default())

    def test_real_metering_empty_populated_and_episode_rhythm_in_shell(self):
        fixture = gtk_metering_conformance.GtkMeteringConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        context = fixture.workflows.context
        assert context is not None
        fixture.workflows.create_household(context, 'Synthetic household')
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(DesktopApplication(fixture.workflows))
        app.win = Gtk.Window(title='Synthetic metering layout')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.stack.set_transition_duration(0)
        exact_stack_host(app)
        for variant in ('empty', 'populated', 'absent', 'installed', 'removed'):
            if variant == 'populated':
                fixture.setup_controls()
            elif variant == 'absent':
                fixture.prepare(fixture.page.adopt_absent, {})
            elif variant == 'installed':
                fixture.prepare(fixture.page.install, {'main': '100'})
            elif variant == 'removed':
                fixture.prepare(fixture.page.remove, {'main': '105'})
            app.btn_meters.emit('clicked')
            if variant == 'populated':
                app.meters.households.set_selected_key(fixture.page.household_id)
            for width in (450, 760):
                allocate_stack(self, app, width)
                page = app.meters
                for entry, button in ((page.address, page.create_household),
                                      (page.supplier_name, page.create_supplier),
                                      (page.account_number, page.create_account)):
                    field = entry.get_parent().compute_bounds(app.win)[1]
                    area = button.get_parent().compute_bounds(app.win)[1]
                    self.assertEqual(16, round(area.get_y() - field.get_y() - field.get_height()))
                for row in [n for n in descendants(page.widget) if n.has_css_class('form-field')]:
                    children = [n for n in descendants(row) if n.get_parent() is row and n.get_visible()]
                    for first, second in zip(children, children[1:]):
                        a, b = first.compute_bounds(app.win)[1], second.compute_bounds(app.win)[1]
                        self.assertEqual(8, round(b.get_y() - a.get_y() - a.get_height()))
                self.assertEqual(4, sum(n.has_css_class('main-content-card') for n in descendants(page.widget)))
                if variant != 'empty':
                    self.assertEqual(fixture.page.streams.get_selected_key(), page.streams.get_selected_key())
                    self.assertIn('PAY-1', page.accounts.get_text())
                if variant in ('installed', 'removed'):
                    self.assertIn('Епізод 1', page.history.get_text())
                capture(app.win, f'metering-{variant}-{width}')

    def test_actual_dashboard_quick_report_focus_has_no_exterior_pixels(self):
        callbacks = GtkRecordingDashboardCallbacks()
        dashboard = GtkDashboard(StubDashboardWorkflow(maximal_dashboard_screen()), callbacks)
        dashboard.refresh()
        window = Gtk.Window(title='Synthetic dashboard focus', default_width=960, default_height=700)
        self.addCleanup(window.destroy)
        window.set_child(dashboard.widget)
        report = next(n for n in descendants(dashboard.widget) if isinstance(n, Gtk.Button) and n.get_label() == 'Швидкий звіт')
        manager = Adw.StyleManager.get_for_display(window.get_display())
        original = manager.get_color_scheme()
        self.addCleanup(manager.set_color_scheme, original)
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            window.present()
            report.set_state_flags(Gtk.StateFlags.NORMAL, True)
            settle()
            normal = capture(window, f'dashboard-normal-{int(scheme)}')
            geometry = bounds(report, window)
            rect = report.compute_bounds(window)[1]
            x, y, width, height = map(round, (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
            self.assertTrue(report.grab_focus())
            report.set_state_flags(Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE, True)
            settle()
            focused = capture(window, f'dashboard-focused-{int(scheme)}')
            self.assertEqual(geometry, bounds(report, window))
            for offset in (1, 2, 3, 4):
                for point in ((x + width // 2, y - offset), (x + width // 2, y + height + offset),
                              (x - offset, y + height // 2), (x + width + offset, y + height // 2)):
                    self.assertEqual(normal.getpixel(point), focused.getpixel(point), point)
            self.assertNotEqual(normal.getpixel((x + width // 2, y + 5)), focused.getpixel((x + width // 2, y + 5)))
            before = len(callbacks.calls)
            self.assertTrue(report.activate())
            settle()
            settle()
            self.assertEqual(before + 1, len(callbacks.calls))
            self.assertEqual(('report', '2026-06'), callbacks.calls[-1])

    def test_compact_sidebar_banner_and_dropdown_focus_stays_inside_buttons(self):
        fixture = gtk_metering_conformance.GtkMeteringConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        context = fixture.workflows.context
        assert context is not None
        fixture.workflows.create_household(context, 'Synthetic household')
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(DesktopApplication(fixture.workflows))
        app.win = Gtk.Window(title='Synthetic focus roles', default_width=1200, default_height=900)
        self.addCleanup(app.win.destroy)
        with patch.object(app, 'refresh_log_banner', return_value=False):
            app.build_ui()
        app.stack.set_transition_duration(0)
        manager = Adw.StyleManager.get_for_display(app.win.get_display())
        original = manager.get_color_scheme()
        self.addCleanup(manager.set_color_scheme, original)
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            with patch.object(app.workflows, 'dashboard', return_value=maximal_dashboard_screen()):
                app.switch_tab('dashboard')
            app.log_banner_label.set_text('Synthetic application notification')
            app.log_banner.set_visible(True)
            app.win.present()
            settle()
            compact = next(n for n in descendants(app.dashboard.widget)
                           if isinstance(n, Gtk.Button) and n.has_css_class('amount-copy-control'))
            banner = next(n for n in descendants(app.log_banner) if isinstance(n, Gtk.Button))
            for role, button in (('compact', compact), ('sidebar', app.btn_hist), ('banner', banner)):
                self.assert_button_focus_pixels(app.win, button, role, scheme)
            app.switch_tab('meters')
            settle()
            dropdown = next(n for n in descendants(app.meters.widget)
                            if isinstance(n, Gtk.DropDown) and n.get_mapped())
            button = next(n for n in descendants(dropdown) if isinstance(n, Gtk.Button))
            self.assert_button_focus_pixels(app.win, button, 'dropdown', scheme)

    def assert_button_focus_pixels(self, window, button, role, scheme):
        self.assertTrue(button.grab_focus())
        settle()
        if role == 'dropdown':
            ancestor = button.get_parent()
            while ancestor is not None and not isinstance(ancestor, Gtk.ScrolledWindow):
                ancestor = ancestor.get_parent()
            self.assertIsNotNone(ancestor)
            assert ancestor is not None
            adjustment = ancestor.get_vadjustment()
            adjustment.set_value(adjustment.get_value() + bounds(button, window)[1] - window.get_height() / 2)
            settle()
        button.set_state_flags(Gtk.StateFlags.NORMAL, True)
        settle()
        normal = capture(window, f'{role}-normal-{int(scheme)}')
        geometry = bounds(button, window)
        x, y, width, height = map(round, geometry)
        self.assertTrue(button.grab_focus())
        button.set_state_flags(Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE, True)
        settle()
        focused = capture(window, f'{role}-focused-{int(scheme)}')
        self.assertEqual(geometry, bounds(button, window))
        for offset in (1, 2, 3):
            for point in ((x + width // 2, y - offset), (x + width // 2, y + height + offset),
                          (x - offset, y + height // 2), (x + width + offset, y + height // 2)):
                self.assertTrue(0 <= point[0] < normal.width and 0 <= point[1] < normal.height, (role, geometry, point))
                self.assertEqual(normal.getpixel(point), focused.getpixel(point), (role, point))
        inset = (x + 3, y + 3, x + width - 3, y + height - 3)
        self.assertNotEqual(normal.crop(inset).tobytes(), focused.crop(inset).tobytes(), role)
        button.set_state_flags(Gtk.StateFlags.NORMAL, True)

class GtkPresentationConsistencyPixels(unittest.TestCase):
    def test_table_header_and_row_rules_are_contiguous_at_all_widths(self):
        from dataclasses import replace

        from application.desktop_contract import DataRow, DataTable, RowRole
        from tests.parity.details_cases import (
            RecordingDetailsCallbacks,
            maximal_details_screen,
        )
        from ui.details import GtkDetails

        Gtk.init()
        install_application_styles(Gdk.Display.get_default())
        manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
        original = manager.get_color_scheme()
        self.addCleanup(manager.set_color_scheme, original)
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            for width in (450, 760, 1200):
                details = GtkDetails(RecordingDetailsCallbacks())
                screen = maximal_details_screen()
                wrapped_table = DataTable(
                    ('Synthetic service heading with enough words to wrap at narrow widths', 'Amount'),
                    (
                        DataRow(('Synthetic service description with enough words to wrap at narrow widths', '12.00 грн')),
                        DataRow(('Synthetic total description with enough words to wrap at narrow widths', '24.00 грн'), role=RowRole.TOTAL),
                    ),
                )
                details.show(replace(screen, title='Synthetic Details', summary=wrapped_table))
                window = Gtk.Window(default_width=width, default_height=1400)
                window.set_child(details.widget)
                window.present()
                try:
                    settle()
                    notebook = next(n for n in descendants(window) if isinstance(n, Gtk.Notebook))
                    for index in range(notebook.get_n_pages()):
                        notebook.set_current_page(index)
                        settle()
                        picture = capture(window, f'consistent-table-{int(scheme)}-{width}-{index}')
                        for table in [n for n in descendants(notebook.get_nth_page(index)) if isinstance(n, Gtk.Grid)]:
                            headers = sorted([n for n in descendants(table) if n.has_css_class('details-grid-header')], key=lambda n: bounds(n, window)[0])
                            for left, right in zip(headers, headers[1:]):
                                ax, ay, aw, ah = map(round, bounds(left, window))
                                bx, by, bw, bh = map(round, bounds(right, window))
                                self.assertEqual(ax + aw, bx)
                                self.assertEqual((ay, ah), (by, bh))
                                if 0 <= ay + 2 < picture.height:
                                    samples = [picture.getpixel((x, ay + 2)) for x in (bx - 2, bx - 1, bx, bx + 1)]
                                    self.assertEqual([samples[0]] * 4, samples)
                                    self.assertNotEqual(samples[0], picture.getpixel((ax + 2, ay - 2)))
                            cells = [n for n in descendants(table) if isinstance(n, Gtk.Label) and not n.has_css_class('details-grid-header')]
                            if index == 0 and headers and headers[0].get_text() == wrapped_table.headers[0]:
                                for row in range(3):
                                    left = table.get_child_at(0, row)
                                    right = table.get_child_at(1, row)
                                    ax, ay, aw, ah = map(round, bounds(left, window))
                                    bx, by, bw, bh = map(round, bounds(right, window))
                                    self.assertEqual((ay, ah), (by, bh), (width, row))
                                    self.assertEqual(ax + aw, bx)
                                    if width == 450:
                                        self.assertGreater(ah, 40, (row, ah))
                                    if row and 0 <= ay + ah - 1 < picture.height:
                                        samples = [picture.getpixel((x, ay + ah - 1)) for x in (bx - 2, bx - 1, bx, bx + 1)]
                                        self.assertEqual([samples[0]] * 4, samples)
                                self.assertFalse(any(n.has_css_class('main-content-card') for n in (table, table.get_parent())))
                            for cell in cells:
                                x, y, w, h = map(round, bounds(cell, window))
                                self.assertEqual(Gtk.Align.FILL, cell.get_halign())
                                self.assertIn(cell.get_xalign(), (0, 1))
                                if 0 <= y + h - 1 < picture.height:
                                    self.assertEqual(picture.getpixel((x + 2, y + h - 1)), picture.getpixel((x + w - 2, y + h - 1)))
                finally:
                    window.destroy()

    def test_card_paint_matches_native_sections_and_report_at_every_width(self):
        from tests.parity.reporting_cases import quick_report_screen
        from ui.form_style import FormPage, content_card, entry_row
        from ui.reporting_forms import GtkQuickReport

        Gtk.init()
        install_application_styles(Gdk.Display.get_default())
        manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
        original = manager.get_color_scheme()
        self.addCleanup(manager.set_color_scheme, original)
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            reference = None
            for width in (450, 760, 1200):
                page = FormPage('Synthetic cards')
                group = page.add_section('Native section')
                entry_row(group, 'Field', 'Value')
                box = content_card()
                box.append(Gtk.Label(label='Plain substantive content'))
                page._append(box)
                report = GtkQuickReport(quick_report_screen(), lambda _text: None)
                for family, widget in (('page', page.widget), ('report', report.widget)):
                    window = Gtk.Window(default_width=width, default_height=1200)
                    window.set_child(widget)
                    window.present()
                    try:
                        settle()
                        cards = [n for n in descendants(window) if n.has_css_class('main-content-card')]
                        self.assertTrue(cards)
                        # PreferencesGroup keeps an unused native boxed list beside
                        # our arbitrary-widget content; it must paint no nested card.
                        for native in [n for n in descendants(window) if isinstance(n, Gtk.ListBox)]:
                            self.assertEqual((0, 0), (native.get_width(), native.get_height()))
                        for backdrop in (False, True):
                            for card in cards:
                                if backdrop:
                                    card.set_state_flags(Gtk.StateFlags.BACKDROP, False)
                                else:
                                    card.unset_state_flags(Gtk.StateFlags.BACKDROP)
                            settle()
                            picture = capture(window, f'consistent-card-{family}-{int(scheme)}-{width}-{backdrop}')
                            for card in cards:
                                x, y, w, h = map(round, bounds(card, window))
                                child = card.get_first_child()
                                cx, cy, _, _ = bounds(child, window)
                                self.assertEqual((25, 25), (round(cx - x), round(cy - y)))
                                if y + h > picture.height:
                                    continue
                                # Compare straight edge, surface and rounded corner paint.
                                observed = tuple(picture.getpixel((x + dx, y + dy)) for dx, dy in ((w // 2, 0), (w // 2, 8), (0, 0), (2, 2), (10, 1)))
                                self.assertNotEqual(observed[0], observed[1])
                                self.assertNotEqual(observed[0], observed[2])
                                if reference is None:
                                    reference = observed
                                self.assertEqual(reference, observed, (scheme, width, family, backdrop))
                    finally:
                        window.destroy()
