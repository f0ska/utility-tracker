"""Independent live-shell destination and visible content-surface falsifier."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
import ctypes
import json
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gi

gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk

from application.desktop.contract import DataTable, HistoryFilter, RefreshTarget
from composition import DesktopApplication
from composition.gtk_application import UtilityTrackerApp
from composition.gtk_startup import run_gtk_application
from database_safety import DatabaseWriterLock
from gtk_ui.styles import install_application_styles
from paths import APP_ID
from tests import gtk_household_conformance, test_desktop_installer
from tests.gtk_form_style_conformance import assert_muted_breadcrumb
from tests.gtk_layout_polish_conformance import (
    allocate_stack,
    bounds,
    capture,
    descendants,
    exact_stack_host,
)
from tests.parity.dashboard_cases import maximal_dashboard_screen
from tests.parity.details_cases import maximal_details_screen


class GtkSurfaceRoutesConformanceTests(unittest.TestCase):
    def setUp(self):
        Gtk.init()
        install_application_styles(Gdk.Display.get_default())
        self.records = []

    def shell(self, workflows):
        app = UtilityTrackerApp(DesktopApplication(workflows))
        app.win = Gtk.Window(title='Synthetic surface route matrix')
        self.addCleanup(app.win.destroy)
        app.build_ui()
        app.stack.set_transition_duration(0)
        exact_stack_host(app)
        return app

    def inspect(self, app, variant, route, width):
        manager = Adw.StyleManager.get_for_display(Gdk.Display.get_default())
        original = manager.get_color_scheme()
        try:
            for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
                manager.set_color_scheme(scheme)
                self._inspect(app, f'{variant}-{int(scheme)}', route, width)
        finally:
            manager.set_color_scheme(original)

    def _inspect(self, app, variant, route, width):
        allocations = allocate_stack(self, app, width)
        root = app.stack.get_visible_child()
        nodes = list(descendants(root))
        tab_labels = {notebook.get_tab_label(notebook.get_nth_page(i))
                      for notebook in nodes if isinstance(notebook, Gtk.Notebook)
                      for i in range(notebook.get_n_pages())}
        cards = [n for n in nodes if n.get_mapped() and n.has_css_class('main-content-card')]
        excluded = []
        details = app.stack.get_visible_child_name() == "details"
        leaves = 0
        for node in nodes:
            if not node.get_mapped() or not isinstance(node, (Gtk.Label, Gtk.Button, Gtk.Entry, Gtk.DropDown, Gtk.CheckButton)):
                continue
            # Notebook tab labels are shell navigation, outside tab content.
            if node in tab_labels:
                continue
            parent = node
            while parent is not None and parent is not root and not parent.has_css_class('main-content-card'):
                parent = parent.get_parent()
            if parent is None or not parent.has_css_class('main-content-card'):
                text = node.get_text() if isinstance(node, Gtk.Label) else node.get_label() if isinstance(node, Gtk.Button) else ''
                # Explicit open roles are checked against live adapters and workflow output,
                # rather than treating all labels/buttons as non-content.
                role = self.open_role(app, node, root, details)
                self.assertIsNotNone(role, (variant, route, type(node).__name__, text))
                excluded.append([role, text])
            else:
                self.assertFalse(self.is_page_heading(node), (variant, route))
            leaves += 1
        headings = []
        for row in nodes:
            if not hasattr(row, 'commands') or not row.get_mapped():
                continue
            title = row.title
            commands = row.commands.get_layout_manager()._children(row.commands) if row.commands is not None else []
            row_rect = bounds(row, app.win)
            self.assertEqual(0, title.get_xalign())
            self.assertEqual(row_rect[0], bounds(title, app.win)[0])
            measured = [(node, bounds(node, app.win)) for node in [title, *commands]]
            for node, (x, y, w, h) in measured:
                self.assertGreater(w, 0)
                self.assertGreaterEqual(x, row_rect[0])
                self.assertLessEqual(x + w, row_rect[0] + row_rect[2])
                self.assertLessEqual(abs(y + h / 2 - row_rect[1] - row_rect[3] / 2), 1)
                if isinstance(node, Gtk.Button):
                    self.assertTrue(node.get_child().get_wrap())
            ordered = sorted(rect for _, rect in measured)
            for first, second in zip(ordered, ordered[1:]):
                self.assertEqual(16 if bounds(title, app.win) in (first, second) else 6, round(second[0] - first[0] - first[2]))
            headings.append([title.get_text(), [rect for _, rect in measured]])
        if route == 'history':
            periods = app.workflows.history().periods[app.history._page * 12:(app.history._page + 1) * 12]
            areas = [n for n in nodes if n.has_css_class('history-summaries-grid')]
            self.assertEqual(len(periods), len(areas))
            for period, area in zip(periods, areas):
                summaries = []
                child = area.get_first_child()
                while child is not None:
                    summaries.append(child)
                    child = child.get_next_sibling()
                self.assertEqual([f'{item.title}: {item.status_text}' for item in period.services],
                                 [label.get_text() for label in summaries])
                rects = [bounds(label, area) for label in summaries]
                card = area.get_parent().get_parent()
                ax, ay, aw, ah = bounds(area, app.win)
                cx, cy, cw, ch = bounds(card, app.win)
                self.assertEqual(21, round(ax - cx))
                self.assertLessEqual(round(ax + aw), round(cx + cw - 21))
                self.assertLessEqual(round(ay + ah), round(cy + ch - 21))
                for x, y, w, h in rects:
                    self.assertGreaterEqual(x, 0)
                    self.assertGreaterEqual(y, 0)
                    self.assertLessEqual(x + w, aw)
                    self.assertLessEqual(y + h, ah)
                natural = max((label.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for label in summaries), default=0)
                if len(summaries) == 5 and area.get_width() >= 3 * natural + 36:
                    self.assertGreater(rects[4][0], rects[1][0])
                    self.assertEqual(rects[0][1], rects[4][1])
        image = capture(app.win, f'surfaces-{variant}-{route}-{width}')
        for row in [n for n in nodes if hasattr(n, 'commands') and n.get_mapped()]:
            x, y, w, h = map(round, bounds(row.title, app.win))
            if 0 <= y and y + h <= image.height:
                colors = set(image.crop((x, y, x + w, y + h)).getdata())
                self.assertTrue({(41, 53, 67), (225, 230, 237)} & colors, (variant, route, row.title.get_text()))
        if details:
            tables = [node for node in nodes if node.get_mapped() and node.has_css_class('details-grid')]
            self.assertTrue(tables, (variant, route))
            for table in tables:
                x, y, w, h = map(round, bounds(table, app.win))
                cells = [n for n in descendants(table) if n.get_parent() is table and n.get_mapped()]
                if cells:
                    # Grid coordinates start at its content origin; window bounds include CSS.
                    left = min(bounds(cell, app.win)[0] for cell in cells)
                    self.assertEqual(0, round(left - bounds(table, app.win)[0]), (variant, route))
                    self.assertTrue(all(bounds(cell, app.win)[1] >= y for cell in cells))
                context = table.get_style_context()
                self.assertEqual(0, context.get_border().left)
                self.assertEqual(0, context.get_padding().left)
                tab = table.get_parent()
                self.assertTrue(tab.has_css_class('details-tab-content'))
                self.assertEqual(16, tab.get_style_context().get_padding().left)
                notebook = next(n for n in nodes if isinstance(n, Gtk.Notebook))
                self.assertTrue(notebook.has_css_class('details-notebook'))
                self.assertEqual(1, notebook.get_style_context().get_border().left)
        geometry = []
        edges = []
        standard_edges = []
        dark = Adw.StyleManager.get_for_display(app.win.get_display()).get_dark()
        selection_surface = (40, 59, 80) if dark else (231, 237, 244)
        for card in cards:
            ok, rect = card.compute_bounds(app.win)
            self.assertTrue(ok)
            self.assertGreater(rect.get_width(), 50)
            self.assertGreater(rect.get_height(), 50)
            child = card.get_first_child()
            while child is not None and not child.should_layout():
                child = child.get_next_sibling()
            self.assertIsNotNone(child)
            assert child is not None
            inner = child.compute_bounds(app.win)[1]
            self.assertEqual(21, round(inner.get_x() - rect.get_x()), (variant, route))
            self.assertEqual(21, round(inner.get_y() - rect.get_y()), (variant, route))
            x, y, w, h = map(round, (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
            geometry.append([x, y, w, h])
            if x >= 0 and y >= 0 and x + w <= image.width and y + h <= image.height:
                border = image.getpixel((x + w // 2, y))
                surface = image.getpixel((x + w // 2, y + 10))
                self.assertNotEqual(border, surface, (variant, route, border, surface, (x, y, w, h), [image.getpixel((x + w // 2, y + dy)) for dy in range(-2, 4)]))
                # Rounded corner stays outside the straight top edge.
                corner = image.getpixel((x + 1, y + 1))
                self.assertNotEqual(border, corner, (variant, route))
                edges.append([border, surface])
                if card.has_css_class('selection-total'):
                    self.assertEqual(selection_surface, surface, (variant, route))
                else:
                    standard_edges.append([border, surface])
        # Direct vertical card siblings have one common 24 px boundary.
        for first, second in zip(cards, cards[1:]):
            if first.get_parent() is second.get_parent():
                a, b = first.compute_bounds(app.win)[1], second.compute_bounds(app.win)[1]
                if b.get_y() >= a.get_y() + a.get_height():
                    self.assertEqual(24, round(b.get_y() - a.get_y() - a.get_height()), (variant, route))
        if variant.startswith('household') and route in ('services', 'service-account'):
            for row in nodes:
                if not hasattr(row, 'commands') or not row.get_mapped():
                    continue
                following = row.get_next_sibling()
                while following is not None and not following.get_visible():
                    following = following.get_next_sibling()
                if following is not None and following.has_css_class('main-content-card'):
                    a, b = bounds(row, app.win), bounds(following, app.win)
                    self.assertEqual(24, round(b[1] - a[1] - a[3]), (variant, route, width))
        if standard_edges:
            self.assertEqual([standard_edges[0]] * len(standard_edges), standard_edges, (variant, route))
        self.records.append(dict(variant=variant, route=route, width=width, allocations=allocations, leaves=leaves, headings=headings, excluded=excluded, cards=geometry, edges=edges))

    @staticmethod
    def is_page_heading(node):
        parent = node.get_parent()
        return parent is not None and hasattr(parent, 'commands') and parent.title is node

    def open_role(self, app, node, root, details):
        if details:
            parent = node
            while parent is not None and parent is not root:
                self.assertFalse(parent.has_css_class('main-content-card'))
                parent = parent.get_parent()
            return 'standalone-details-table-or-tab-content'
        if self.is_page_heading(node):
            return 'page-heading'
        ancestor = node
        while ancestor is not None and ancestor is not root:
            if hasattr(ancestor, 'commands'):
                return 'heading-command'
            if ancestor.has_css_class('reminder-banner') or ancestor.has_css_class('reminder-banner-info'):
                return 'page-alert'
            if ancestor.has_css_class('form-error'):
                return 'page-feedback'
            ancestor = ancestor.get_parent()
        if isinstance(node, Gtk.Label):
            text = node.get_text()
            screens = (app.workflows.dashboard(), app.workflows.history())
            if text in {getattr(screen, 'empty_message', None) for screen in screens}:
                return 'empty-page-state'
            if text in ('Налаштування тарифів', 'Особові рахунки', 'Лічильники', 'Оберіть оселю'):
                return 'page-heading-or-absence'
            if text == 'Додайте постачальника, потім вкажіть типи послуг, які він надає.':
                return 'empty-provider-catalogue'
            if app.active_tab == 'catalogue' and text == 'Послуг ще немає.':
                return 'empty-service-catalogue'
            if app.active_tab == 'services' and text == 'Підключень ще немає':
                return 'empty-household-services'
            if text.startswith('Оселя: '):
                return 'household-identity'
        if app.active_tab == 'service-account':
            return 'account-balance-filters-or-ledger'
        if app.active_tab == 'catalogue' and isinstance(node, Gtk.Button) and node.get_label() == 'Додати послугу':
            return 'catalogue-create-service'
        if app.active_tab == 'catalogue' and isinstance(node, Gtk.Button) and node.get_css_name() == 'arrow':
            parent = node.get_parent()
            if parent is not None and parent.get_css_name() == 'tabs':
                return 'catalogue-tab-scroll'
        # Native Gtk.Button label nodes inherit the exact open command role.
        if isinstance(node, Gtk.Label) and isinstance(node.get_parent(), Gtk.Button):
            return self.open_role(app, node.get_parent(), root, details)
        return None

    def assert_native_tab_scroll(self, app):
        import ctypes
        from ctypes.util import find_library

        from gi.repository import GdkX11

        from tests.gtk_form_style_conformance import settle

        x11 = ctypes.CDLL(find_library('X11'))
        xtst = ctypes.CDLL(find_library('Xtst'))
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        display = x11.XOpenDisplay(None)
        self.assertTrue(display)
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_uint
        xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        def key(symbol):
            code = x11.XKeysymToKeycode(display, symbol)
            for pressed in (1, 0):
                xtst.XTestFakeKeyEvent(display, code, pressed, 0)
            x11.XFlush(display)
            settle()
            settle()
        try:
            for activation, row_count, width in ((a, count, width) for count in (1, 40) for a, width in zip(('pointer', 'keyboard', 'programmatic'), (450, 760, 1200))):
                # Each rebuild supplies a fresh Notebook and controller.
                screen = maximal_details_screen()
                tall = replace(screen, summary=replace(screen.summary, rows=screen.summary.rows * row_count))
                app.details.show(tall)
                allocate_stack(self, app, width)
                notebook = next(n for n in descendants(app.details.widget) if isinstance(n, Gtk.Notebook))
                back = next(n for n in descendants(app.details.widget) if isinstance(n, Gtk.Button) and n.get_label() == 'Назад')
                back.grab_focus()
                adjustment = app.details.widget.get_vadjustment()
                adjustment.set_value(0)
                settle()
                if activation == 'pointer':
                    tab = notebook.get_tab_label(notebook.get_nth_page(1))
                    x, y, w, h = bounds(tab, app.win)
                    ox, oy, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
                    xid = GdkX11.X11Surface.get_xid(app.win.get_surface())
                    x11.XTranslateCoordinates(display, xid, x11.XDefaultRootWindow(display), 0, 0, ctypes.byref(ox), ctypes.byref(oy), ctypes.byref(child))
                    xtst.XTestFakeMotionEvent(display, -1, ox.value + round(x + w / 2), oy.value + round(y + h / 2), 0)
                    for pressed in (1, 0):
                        xtst.XTestFakeButtonEvent(display, 1, pressed, 0)
                    x11.XFlush(display)
                elif activation == 'keyboard':
                    key(0xFF09)
                    key(0xFF53)
                else:
                    notebook.set_current_page(1)
                settle()
                settle()
                self.assertEqual(1, notebook.get_current_page(), activation)
                self.assertEqual(0, adjustment.get_value(), activation)
                for value in (0, 300):
                    value = min(value, max(0, adjustment.get_upper() - adjustment.get_page_size()))
                    adjustment.set_value(value)
                    for page in (0, 1, 0):
                        notebook.set_current_page(page)
                        settle()
                        self.assertEqual(value, adjustment.get_value(), (activation, page))
                notebook.grab_focus()
                settle()
                back.grab_focus()
                settle()
                self.assertLess(adjustment.get_value(), 100)
        finally:
            x11.XCloseDisplay(display)
            app.show_details_view(app.details_period, app.details_origin)

    def details_back(self, app, heading, parent):
        allocate_stack(self, app, 450)
        nodes = list(descendants(app.details.widget))
        title = next(node for node in nodes if node.has_css_class('page-title'))
        self.assertTrue(title.get_mapped())
        self.assertEqual(heading, title.get_text())
        assert_muted_breadcrumb(self, title, parent)
        backs = [node for node in nodes if isinstance(node, Gtk.Button) and node.get_mapped()
                 and 'Назад' in (node.get_label() or '')]
        self.assertEqual(['← Назад'], [button.get_label() for button in backs])
        tx, ty, tw, th = bounds(title, app.details.widget)
        bx, by, bw, bh = bounds(backs[0], app.details.widget)
        self.assertLess(tx + tw, bx)
        self.assertAlmostEqual(ty + th / 2, by + bh / 2, delta=1)
        self.assertLessEqual(bx + bw, app.details.widget.get_width())
        return backs[0]

    def destinations(self, app, variant, details_period=None):
        model = app.stack.get_pages()
        names = {model.get_item(i).get_name() for i in range(model.get_n_items())}
        self.assertEqual({
            'dashboard', 'history', 'service-account', 'meters', 'services',
            'catalogue', 'details', 'household-management', 'settings',
        }, names)
        sidebar = [n for n in descendants(app.win) if isinstance(n, Gtk.Button) and n.has_css_class('sidebar-button')]
        reached = set()
        for button in sidebar:
            button.emit('clicked')
            route = app.stack.get_visible_child_name()
            reached.add(route)
            for width in (450, 760):
                self.inspect(app, variant, route, width)
        self.assertEqual(names - {'details', 'household-management', 'service-account'}, reached)
        selector = app.household_shell.selector
        if selector is not None:
            previous = selector.get_selected_key()
            selector.set_selected_key(app.household_shell.MANAGEMENT)
            self.assertEqual('household-management', app.stack.get_visible_child_name())
            self.assertFalse(any(button.has_css_class('sidebar-button-active') for button in sidebar))
            for width in (450, 760):
                self.inspect(app, variant, 'household-management', width)
            selector = app.household_shell.selector
            assert selector is not None
            selector.set_selected_key(previous)
        if details_period:
            for origin, parent in (('dashboard', 'Панель'), ('history', 'Історія')):
                app.switch_tab(origin)
                retained_filter = HistoryFilter(start_month=details_period)
                if origin == 'history':
                    app.history.refresh(retained_filter)
                screen = app.workflows.dashboard() if origin == 'dashboard' else app.workflows.history()
                caption = 'Детально' if origin == 'dashboard' else screen.periods[0].actions[0].label
                command = next(n for n in descendants(app.stack.get_visible_child())
                               if isinstance(n, Gtk.Button) and n.get_label() == caption)
                command.emit('clicked')
                self.assertEqual('details', app.stack.get_visible_child_name())
                self.assertEqual('details', app.active_tab)
                self.assertEqual(origin, app.details_origin)
                self.assertEqual(details_period, app.details_period)
                self.assertEqual([app.btn_hist], [b for b in sidebar if b.has_css_class('sidebar-button-active')])
                heading = f'{parent} > {app.workflows.details(details_period).title}'
                self.details_back(app, heading, parent)
                self.assert_native_tab_scroll(app)
                notebook = next(n for n in descendants(app.details.widget) if isinstance(n, Gtk.Notebook))
                for tab in range(notebook.get_n_pages()):
                    notebook.set_current_page(tab)
                    for width in (450, 760):
                        self.inspect(app, variant, f'details-{origin}-tab{tab}', width)
                app._apply_refreshes({RefreshTarget.DETAILS})
                self.details_back(app, heading, parent).emit('clicked')
                self.assertEqual(origin, app.stack.get_visible_child_name())
                if origin == 'history':
                    self.assertEqual(retained_filter, app.history._filters)
                expected_active = app.btn_dash if origin == 'dashboard' else app.btn_hist
                self.assertEqual([expected_active], [b for b in sidebar if b.has_css_class('sidebar-button-active')])

    def test_fresh_activation_highlights_visible_dashboard_after_settings(self):
        fixture = gtk_household_conformance.GtkHouseholdConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = UtilityTrackerApp(DesktopApplication(fixture.workflow), standalone=True)
        app.set_application_id(f'{app.get_application_id()}.SidebarActivationTest')
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app.register(None)
            app.activate()
            first_window = app.win
            self.addCleanup(first_window.destroy)
            app.btn_settings.emit('clicked')
            self.assertEqual('settings', app.stack.get_visible_child_name())
            self.assertTrue(app.btn_settings.has_css_class('sidebar-button-active'))

            app.activate()
            self.addCleanup(app.win.destroy)
            self.assertIsNot(first_window, app.win)
            self.assertEqual('dashboard', app.stack.get_visible_child_name())
            self.assertFalse(app.btn_settings.has_css_class('sidebar-button-active'))
            active_buttons = [
                node for node in descendants(app.win)
                if isinstance(node, Gtk.Button) and node.has_css_class('sidebar-button-active')
            ]
            self.assertEqual([app.btn_dash], active_buttons)

    def test_dashboard_even_and_odd_cards_fit_actual_narrow_and_wide_content(self):
        fixture = gtk_household_conformance.GtkHouseholdConformanceTests('runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = self.shell(fixture.workflow)
        screen = maximal_dashboard_screen()
        for count in (2, 3):
            with patch.object(app.workflows, 'dashboard', return_value=replace(screen, cards=(screen.cards[0],) * count)):
                app.switch_tab('dashboard')
                for width in (450, 760):
                    self.inspect(app, f'dashboard-{count}', 'dashboard', width)
                    area = next(n for n in descendants(app.dashboard.widget) if n.has_css_class('dashboard-cards'))
                    cards = [n for n in descendants(area) if n.has_css_class('dashboard-card')]
                    rects = [bounds(card, area) for card in cards]
                    pair_minimum = 2 * max(card.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                                           for card in cards) + 24
                    if area.get_width() < pair_minimum:
                        self.assertTrue(all(rect[0] == 0 and rect[2] == area.get_width() for rect in rects))
                    else:
                        self.assertEqual(rects[0][1], rects[1][1])
                        self.assertEqual(24, rects[1][0] - rects[0][0] - rects[0][2])
                        if count == 3:
                            self.assertLessEqual(abs(rects[-1][0] - (area.get_width() - rects[-1][2]) / 2), 1)
                    for card in cards:
                        for node in descendants(card):
                            if node.get_mapped() and isinstance(node, (Gtk.Label, Gtk.Button, Gtk.CheckButton)):
                                x, _, w, _ = bounds(node, card)
                                self.assertGreaterEqual(x, 0)
                                self.assertLessEqual(x + w, card.get_width())
                    check = next(n for n in descendants(area) if isinstance(n, Gtk.CheckButton) and n.get_sensitive())
                    check.set_active(True)
                    self.inspect(app, f'dashboard-{count}-selection', 'dashboard', width)
                    check.set_active(False)

    def test_startup_flows_and_dynamic_services_at_actual_narrow_and_wide_widths(self):
        from datetime import datetime
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from adapters.onboarding_sqlite import SQLiteHouseholdInitialConfiguration
        from application.onboarding import HouseholdOnboardingWorkflow
        from core.service_presets import BUILT_IN_PRESETS
        from gtk_ui.onboarding import GtkInitialConfiguration
        from tests.gtk_form_standardization_conformance import presentation_observations
        from tests.gtk_form_style_conformance import settle
        from tests.gtk_onboarding_conformance import removal_button

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        household = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(
            Path(directory.name) / 'startup.sqlite', now=datetime(2026, 2, 21)))
        window = Gtk.Window(title='Synthetic startup widths')
        self.addCleanup(window.destroy)
        page = GtkInitialConfiguration(household, lambda: None, lambda: None)
        window.set_child(page.widget)
        states = ('zero', 'added', 'duplicate', 'removed')
        for state in states:
            if state == 'added':
                for preset in BUILT_IN_PRESETS.all():
                    page.add_buttons[preset.key].emit('clicked')
            elif state == 'duplicate':
                page.add_buttons['water'].emit('clicked')
                for row in page.rows:
                    row[5].set_active(True)
            elif state == 'removed':
                removal_button(page.rows[-1][-1]).emit('clicked')
            for width in (450, 760):
                window.set_default_size(width, 900)
                window.present()
                settle()
                self.assertEqual(width, window.get_width(), state)
                self.assertEqual(width, page.widget.get_width(), state)
                nodes = list(descendants(page.widget))
                cards = [n for n in nodes if n.has_css_class('main-content-card')]
                expected = 1 + len(page.rows)
                self.assertEqual(expected, len(cards))
                for node in [page.page.header, page.page.body.get_last_child()]:
                    self.assertFalse(node.has_css_class('main-content-card'))
                for card in cards:
                    x, _, w, _ = bounds(card, window)
                    self.assertGreaterEqual(x, 24)
                    self.assertLessEqual(x + w, width - 24)
                capture(window, f'startup-{state}-{width}')
            self.records.extend(presentation_observations(self, window))
        window.destroy()

    def test_shell_destinations_visible_leaves_and_card_edges(self):
        household = gtk_household_conformance.GtkHouseholdConformanceTests('runTest')
        household.setUp()
        self.addCleanup(household.doCleanups)
        other = self.shell(household.workflow)
        self.destinations(other, 'household-populated', '2026-01')
        empty = household.store.create_household('Synthetic empty').household_id
        household.workflow.select_household(empty)
        other._workspace_changed()
        self.destinations(other, 'household-empty')
        # Preserve all notebook branches including zero rows and missing readings/calculation.
        details = maximal_details_screen()
        details = replace(details, summary=DataTable(details.summary.headers, ()),
                          settlements=DataTable(details.settlements.headers, ()))
        other.details.show(details)
        other.stack.set_visible_child_name('details')
        notebook = next(n for n in descendants(other.details.widget) if isinstance(n, Gtk.Notebook))
        for tab in range(notebook.get_n_pages()):
            notebook.set_current_page(tab)
            for width in (450, 760):
                self.inspect(other, 'zero-rows-missing-calculation', f'details-tab{tab}', width)
        directory = os.environ.get('GTK_FORM_RENDER_DIR')
        if directory:
            with open(os.path.join(directory, 'surface-route-runtime-matrix.json'), 'w') as stream:
                json.dump(self.records, stream, indent=2)

    def test_shell_service_account_surface_returns_to_services(self):
        household = gtk_household_conformance.GtkHouseholdConformanceTests('runTest')
        household.setUp()
        self.addCleanup(household.doCleanups)
        app = self.shell(household.workflow)

        app.btn_services.emit('clicked')
        app.services.controls['accounts'].emit('clicked')
        app.services.controls[household.accounts[household.a].account_id].emit('clicked')
        self.assertEqual('service-account', app.stack.get_visible_child_name())
        self.assertTrue(app.btn_services.has_css_class('sidebar-button-active'))
        for width in (450, 760):
            self.inspect(app, 'household-populated', 'service-account', width)
        app.accounts.controls['back'].emit('clicked')
        self.assertEqual('services', app.stack.get_visible_child_name())
        self.assertIn('back', app.services.controls)


class GtkDesktopIconConformanceTests(unittest.TestCase):
    def test_launcher_uses_the_install_root_without_publishing_to_the_launch_root(self):
        harness = test_desktop_installer.DesktopInstallerTests()
        self.addCleanup(harness.doCleanups)
        result, home = harness._run("gtk", "--icon", "dark", data_root="install root")
        self.assertEqual(0, result.returncode, result.stderr)
        shortcut = home / "Desktop" / f"{APP_ID}.desktop"
        self.assertEqual("dark", self._launch(harness, home, shortcut))
        self.assertFalse(self._installed_icon(home).exists())

    def test_direct_start_renders_selected_artwork_and_only_bootstraps_a_missing_icon(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            installed = self._installed_icon(home)
            installed.parent.mkdir(parents=True)
            generic = installed.with_name("icon.svg")
            generic.write_bytes(b"left untouched")
            root = test_desktop_installer.ROOT
            light = (root / "assets/icon-light.svg").read_bytes()
            dark = (root / "assets/icon-dark.svg").read_bytes()
            legacy = (root / "icon.svg").read_bytes()
            custom = b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#ff00ff"/></svg>'
            harness = test_desktop_installer.DesktopInstallerTests()
            for name, artwork in (
                ("light", None),
                ("light", legacy),
                ("light", b"bad icon"),
                ("light", light),
                ("dark", dark),
                ("custom", custom),
            ):
                with self.subTest(name=name, artwork=artwork):
                    if artwork is not None:
                        installed.write_bytes(artwork)
                    self.assertEqual(name, self._launch(harness, home))
                    self.assertEqual(light if artwork is None else artwork, installed.read_bytes())
                    self.assertEqual(b"left untouched", generic.read_bytes())

    @staticmethod
    def _installed_icon(home: Path) -> Path:
        return home / "launch/icons/hicolor/scalable/apps" / f"{APP_ID}.svg"

    @staticmethod
    def _launch(harness, home: Path, shortcut: Path | None = None) -> str:
        return harness._launch(home, shortcut, mode="gtk", probe_file=Path(__file__).resolve())


def _read_x11_window_icon(xid: int) -> list[int]:
    """Read the published EWMH property using the X11 connection."""
    xlib = ctypes.CDLL("libX11.so.6")
    pointer = ctypes.c_void_p
    atom = ctypes.c_ulong
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = pointer
    xlib.XCloseDisplay.argtypes = [pointer]
    xlib.XInternAtom.argtypes = [pointer, ctypes.c_char_p, ctypes.c_int]
    xlib.XInternAtom.restype = atom
    xlib.XFree.argtypes = [pointer]
    xlib.XGetWindowProperty.argtypes = [
        pointer, ctypes.c_ulong, atom, ctypes.c_long, ctypes.c_long, ctypes.c_int, atom,
        ctypes.POINTER(atom), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
    ]
    display = xlib.XOpenDisplay(None)
    if not display:
        raise RuntimeError("an X11 display is required for the GTK icon test")
    data = ctypes.POINTER(ctypes.c_ulong)()
    try:
        property_atom = xlib.XInternAtom(display, b"_NET_WM_ICON", 0)
        kind, format_bits, count, unread = atom(), ctypes.c_int(), atom(), atom()
        result = xlib.XGetWindowProperty(
            display, xid, property_atom, 0, 65536, 0, 0,
            ctypes.byref(kind), ctypes.byref(format_bits), ctypes.byref(count),
            ctypes.byref(unread), ctypes.byref(data),
        )
        if result != 0 or format_bits.value != 32 or unread.value:
            raise RuntimeError("Expected a complete 32-bit _NET_WM_ICON property")
        return data[:count.value]
    finally:
        if data:
            xlib.XFree(data)
        xlib.XCloseDisplay(display)


if __name__ == "__main__":
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11

    def observed_application(**kwargs):
        app = UtilityTrackerApp(**kwargs)

        def activated(application):
            def observe():
                try:
                    surface = application.win.get_surface()
                    Gdk.Display.get_default().sync()
                    pixels = _read_x11_window_icon(GdkX11.X11Surface.get_xid(surface))
                    width, height = pixels[:2]
                    # Sample the background one quarter across and halfway down.
                    actual = pixels[2 + (height // 2) * width + width // 4] & 0xffffffff
                    observed = {
                        0xffffffff: "light",
                        0xff1e3348: "dark",
                        0xffff00ff: "custom",
                    }.get(actual, f"unexpected icon pixel {actual!r}")
                    output = Path(os.environ["ICON_OBSERVATION"])
                    temporary = output.with_suffix(".tmp")
                    temporary.write_text(observed)
                    temporary.replace(output)
                finally:
                    application.quit()

            GLib.idle_add(observe)

        app.connect_after("activate", activated)
        return app

    with TemporaryDirectory(prefix="utilitytracker-icon-") as directory:
        database = Path(directory) / "fixture.db"
        raise SystemExit(run_gtk_application(
            sys.argv[1:], lambda: database, DatabaseWriterLock, observed_application,
        ))
