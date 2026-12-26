"""Production metering geometry and dashboard keyboard-focus pixel evidence."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
import io
import os
import subprocess
import unittest
from dataclasses import replace
from typing import Any, cast
from unittest.mock import patch

import gi

from tests.gtk_x11 import window_xid

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk
from PIL import Image

from composition.gtk_application import UtilityTrackerApp
from composition.launch import WorkspaceLaunch
from gtk_ui.dashboard import GtkDashboard
from gtk_ui.sidebar_icons import sidebar_image
from gtk_ui.styles import install_application_styles
from tests.gtk_dashboard_conformance import GtkRecordingDashboardCallbacks
from tests.gtk_form_style_conformance import settle
from tests.parity.dashboard_cases import (
    StubDashboardWorkflow,
    maximal_dashboard_screen,
)


def descendants(node):
    yield node
    child = node.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


def capture(window, name):
    raw = subprocess.check_output(['import', '-window', str(window_xid(window)), 'png:-'])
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


def start_inset(node):
    """Border and padding before the content of a widget, whose coordinates start at the content."""
    return -round(bounds(node, node)[0])


def image_colors(image):
    return {color for _count, color in image.getcolors(image.width * image.height)}


class GtkLayoutPolishConformanceTests(unittest.TestCase):
    def setUp(self):
        Gtk.init()
        install_application_styles(Gdk.Display.get_default())

    def test_sidebar_dashboard_icon_has_hollow_tiles(self):
        icon = sidebar_image('dashboard')
        icon.set_halign(Gtk.Align.CENTER)
        button = Gtk.Button(child=icon)
        button.add_css_class('sidebar-button')
        button.add_css_class('sidebar-button-active')
        window = Gtk.Window(child=button)
        self.addCleanup(window.destroy)
        manager = Adw.StyleManager.get_for_display(window.get_display())
        self.addCleanup(manager.set_color_scheme, manager.get_color_scheme())
        window.present()

        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            with self.subTest(scheme=scheme):
                manager.set_color_scheme(scheme)
                settle()
                x, y, _, _ = map(round, bounds(icon, window))
                rendered = capture(window, f'sidebar-icon-{int(scheme)}')
                background = rendered.getpixel((x, y))
                # The upper-left tile has a hollow center and a visible left stroke.
                self.assertEqual(background, rendered.getpixel((x + 5, y + 5)))
                self.assertNotEqual(background, rendered.getpixel((x + 2, y + 5)))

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
            accent = (82, 118, 155) if scheme == Adw.ColorScheme.FORCE_LIGHT else (139, 174, 208)
            inset = [focused.getpixel((x + width // 2, y + dy)) for dy in range(5)]
            self.assertTrue(any(all(abs(a - b) <= 2 for a, b in zip(pixel, accent))
                                for pixel in inset), (accent, inset))
            self.assertNotEqual(normal.crop((x, y, x + width, y + height)).tobytes(),
                                focused.crop((x, y, x + width, y + height)).tobytes())
            before = len(callbacks.calls)
            self.assertTrue(report.activate())
            settle()
            settle()
            self.assertEqual(before + 1, len(callbacks.calls))
            self.assertEqual(('report', '2026-06'), callbacks.calls[-1])

    def test_compact_sidebar_banner_and_dropdown_focus_stays_inside_buttons(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from application.catalogue_storage import CatalogServiceCommand
        from composition import build_desktop_application
        from core.service_catalogue import CatalogService

        directory = self.enterContext(TemporaryDirectory())
        desktop = build_desktop_application(database=Path(directory) / 'focus.sqlite3')
        workflows = desktop.workflows
        context = workflows.context
        assert context is not None
        household = workflows.create_household(context, 'Synthetic household')
        context = workflows.select_household(household.household_id)
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (), ('Водоканал',),
        )
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=desktop))
        app.win = Gtk.Window(title='Synthetic focus roles', default_width=1200, default_height=900)
        self.addCleanup(app.win.destroy)
        with patch.object(app, 'refresh_log_banner', return_value=False):
            app.build_ui()
        app.stack.set_transition_duration(0)
        settings = Gtk.Settings.get_for_display(app.win.get_display())
        self.addCleanup(settings.set_property, 'gtk-enable-animations',
                        settings.get_property('gtk-enable-animations'))
        settings.set_property('gtk-enable-animations', False)
        manager = Adw.StyleManager.get_for_display(app.win.get_display())
        original = manager.get_color_scheme()
        self.addCleanup(manager.set_color_scheme, original)
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            screen = replace(maximal_dashboard_screen(), has_saved_charge=True)
            with patch.object(app.workflows, 'dashboard', return_value=screen):
                app.switch_tab('dashboard')
            app.log_banner_label.set_text('Synthetic application notification')
            app.log_banner.set_visible(True)
            app.win.present()
            settle()
            compact = next(n for n in descendants(app.dashboard.widget)
                           if isinstance(n, Gtk.Button) and n.has_css_class('amount-copy-control'))
            banner = next(n for n in descendants(app.log_banner) if isinstance(n, Gtk.Button))
            for role, button in (('compact', compact), ('sidebar', app.sidebar['history']), ('banner', banner)):
                self.assert_button_focus_pixels(app.win, button, role, scheme)
            app.switch_tab('meters')
            settle()
            add_meter = next(n for n in descendants(app.meters.view.widget)
                             if isinstance(n, Gtk.Button) and n.get_label() == 'Додати лічильник')
            add_meter.emit('clicked')
            settle()
            editor = next(window for window in cast(Any, Gtk.Window).get_toplevels()
                          if window.get_transient_for() == app.win and window.get_mapped()
                          and window.get_title() == 'Додати лічильник')
            try:
                dropdown = next(n for n in descendants(editor)
                                if isinstance(n, Gtk.DropDown) and n.get_mapped())
                button = next(n for n in descendants(dropdown) if isinstance(n, Gtk.Button))
                self.assert_button_focus_pixels(editor, button, 'dropdown', scheme)
            finally:
                editor.close()
                settle()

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
        inset = (x, y, x + width, y + height)
        self.assertNotEqual(normal.crop(inset).tobytes(), focused.crop(inset).tobytes(), role)
        button.set_state_flags(Gtk.StateFlags.NORMAL, True)

class GtkPresentationConsistencyPixels(unittest.TestCase):
    def test_catalogue_uses_full_width_canvas_and_inline_page_actions(self):
        from datetime import date
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from application.catalogue_storage import CatalogServiceCommand
        from composition import build_desktop_application
        from core.service_catalogue import CatalogService
        from gtk_ui.views import GtkPageTabs
        from presentation.catalogue.screen import CatalogueScreen

        Gtk.init()
        display = Gdk.Display.get_default()
        install_application_styles(display)
        manager = Adw.StyleManager.get_for_display(display)
        self.addCleanup(manager.set_color_scheme, manager.get_color_scheme())
        directory = self.enterContext(TemporaryDirectory())
        workflows = build_desktop_application(database=Path(directory) / 'catalogue.sqlite3').workflows
        provider = workflows.create_provider('Мережа').supplier_id
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('water', 'Вода')), (provider,), (),
        )
        tabs = GtkPageTabs()
        catalogue = CatalogueScreen(
            workflows, tabs, today=lambda: date(2026, 12, 7), on_changed=lambda: None,
            on_cutoff_changed=lambda: None, allow_older_provider_actions=False, shared_plans_allowed=lambda: False,
        )
        catalogue.refresh()
        window = Gtk.Window(default_width=1200, default_height=650, child=tabs.widget)
        self.addCleanup(window.destroy)
        window.present()

        page = tabs.pages['services'].widget
        title = next(node for node in descendants(page) if node.has_css_class('page-title'))
        command = next(node for node in descendants(page)
                       if isinstance(node, Gtk.Button) and node.get_label() == 'Додати послугу')
        card = next(node for node in descendants(page) if node.has_css_class('main-content-card'))
        for scheme, canvas in ((Adw.ColorScheme.FORCE_LIGHT, (248, 249, 251)),
                               (Adw.ColorScheme.FORCE_DARK, (28, 34, 43))):
            with self.subTest(scheme=scheme):
                manager.set_color_scheme(scheme)
                settle()
                tx, ty, tw, th = bounds(title, window)
                bx, by, bw, bh = bounds(command, window)
                cx, cy, cw, ch = bounds(card, window)
                self.assertEqual(24, cx)
                self.assertEqual(window.get_width() - 24, cx + cw)
                self.assertEqual(cx, tx)
                self.assertEqual(cx + cw, bx + bw)
                self.assertGreater(bx, tx + tw)
                self.assertAlmostEqual(ty + th / 2, by + bh / 2, delta=1)
                picture = capture(window, f'catalogue-canvas-{int(scheme)}')
                self.assertEqual(canvas, picture.getpixel((int(cx / 2), int(cy + ch / 2))))

    def test_table_header_and_row_rules_are_contiguous_at_all_widths(self):
        from dataclasses import replace

        from application.desktop.contract import DataRow, DataTable, RowRole
        from gtk_ui.details import GtkDetails
        from tests.parity.details_cases import (
            RecordingDetailsCallbacks,
            maximal_details_screen,
        )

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
                        tab_label = notebook.get_tab_label(notebook.get_nth_page(index))
                        tx, ty, tw, th = map(round, bounds(tab_label.get_parent(), window))
                        accent = (82, 118, 155) if scheme == Adw.ColorScheme.FORCE_LIGHT else (139, 174, 208)
                        self.assertIn(accent, [picture.getpixel((tx + tw // 2, py))
                                               for py in range(ty + th - 4, ty + th)])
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
                                    expected = (237, 240, 243) if scheme == Adw.ColorScheme.FORCE_LIGHT else (48, 57, 68)
                                    self.assertEqual(expected, samples[0])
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
        from gtk_ui.form_style import FormPage, content_card, entry_row
        from gtk_ui.reporting_forms import GtkQuickReport
        from tests.parity.reporting_cases import quick_report_screen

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
                                self.assertEqual((21, 21), (round(cx - x), round(cy - y)))
                                if y + h > picture.height:
                                    continue
                                # Compare straight edge, surface and rounded corner paint.
                                observed = tuple(picture.getpixel((x + dx, y + dy)) for dx, dy in ((w // 2, 0), (w // 2, 8), (0, 0), (2, 2), (10, 1)))
                                expected = ((221, 226, 232), (255, 255, 255)) if scheme == Adw.ColorScheme.FORCE_LIGHT else ((59, 70, 83), (37, 45, 56))
                                self.assertEqual(expected, observed[:2])
                                self.assertNotEqual(observed[0], observed[2])
                                if reference is None:
                                    reference = observed
                                self.assertEqual(reference, observed, (scheme, width, family, backdrop))
                    finally:
                        window.destroy()
