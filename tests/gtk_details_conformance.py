# pyright: reportMissingImports=false

import unittest
from dataclasses import replace
from typing import Any, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import (
    DataRow,
    DataTable,
    DetailsScreen,
    UtilityDetailsTab,
)
from gtk_ui.details import GtkDetails
from tests.parity.details_cases import (
    RecordingDetailsCallbacks,
    maximal_details_screen,
)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def buttons(widget, label):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
        and child.get_label() == label
    ]


class GtkDetailsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.callbacks = RecordingDetailsCallbacks()
        self.details = GtkDetails(self.callbacks)
        self.details.show(maximal_details_screen())
        self.window = Gtk.Window()

    def tearDown(self):
        self.window.destroy()

    def _present_in_shell(self, shell_width):
        page = self.details.widget
        parent = page.get_parent()
        if parent is self.window:
            self.window.set_child(None)
        elif parent is not None:
            parent.remove(page)
        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar = Gtk.Box()
        sidebar.set_size_request(200, -1)
        shell.append(sidebar)
        main = Gtk.Box()
        main.set_hexpand(True)
        main.append(page)
        shell.append(main)
        self.window.set_child(shell)
        self.window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        shell.allocate(shell_width, 700, -1, None)
        return main

    def test_screen_renders_summary_settlements_and_utility_tabs(self):
        text = {label.get_text() for label in labels(self.details.widget)}
        self.assertTrue({
            "Деталі за Червень & <2026>",
            "Зведена таблиця рахунків",
            "Оплати та баланс",
            "Особовий рахунок: ELEC-1",
            "День",
            "10450",
            "Енергія",
            "43.20 грн",
            "Нараховується компанією",
        }.issubset(text))

        notebook = next(
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        )
        self.assertEqual(3, notebook.get_n_pages())
        self.assertEqual([
            "Зведена",
            "Електрика",
            "Сміття",
        ], [
            notebook.get_tab_label_text(notebook.get_nth_page(index))
            for index in range(notebook.get_n_pages())
        ])

    def test_table_roles_styles_and_back_callback_are_preserved(self):
        widgets = list(descendants(self.details.widget))
        self.assertTrue(any(
            widget.has_css_class("details-grid-header")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("details-grid-cell")
            for widget in widgets
        ))
        bold_text = {
            widget.get_text()
            for widget in widgets
            if isinstance(widget, Gtk.Label)
            and widget.has_css_class("details-grid-cell-bold")
        }
        self.assertTrue({
            "Разом",
            "100.00 грн",
            "Розраховано",
            "Сплачено",
            "Нараховано",
        }.issubset(bold_text))

        back = buttons(self.details.widget, "Назад")[0]
        self.assertTrue(back.has_css_class("btn-secondary"))
        back.emit("clicked")
        self.assertEqual([("close",)], self.callbacks.calls)

    def test_show_replaces_stale_screen_without_duplicate_tabs(self):
        self.details.show(maximal_details_screen(title="Оновлені деталі"))

        text = {label.get_text() for label in labels(self.details.widget)}
        self.assertIn("Оновлені деталі", text)
        self.assertNotIn("Деталі за Червень & <2026>", text)
        notebooks = [
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        ]
        self.assertEqual(1, len(notebooks))

    def test_failed_render_preserves_the_previous_screen(self):
        screen = maximal_details_screen(title="Некоректні деталі")
        malformed = replace(
            screen.utilities[0],
            totals=(cast(Any, ("broken",)),),
        )
        invalid_screen = replace(screen, utilities=(malformed,))

        with self.assertRaises(ValueError):
            self.details.show(invalid_screen)

        text = {label.get_text() for label in labels(self.details.widget)}
        self.assertIn("Деталі за Червень & <2026>", text)
        self.assertNotIn("Некоректні деталі", text)

    def test_tables_share_readable_rhythm_and_align_amounts(self):
        """Dense details tables need common row rhythm and numeric alignment."""
        grids = [
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Grid)
            and widget.has_css_class("details-grid")
        ]
        self.assertTrue(grids)
        self.assertTrue(all(grid.get_row_spacing() == 0 for grid in grids))
        amount = next(
            label for label in labels(self.details.widget)
            if label.get_text() == "100.00 грн"
        )
        self.assertEqual(1.0, amount.get_xalign())

    def test_desktop_details_routes_need_vertical_but_not_horizontal_scrolling(self):
        """Summary and utility tabs fit the 824px desktop client area."""
        self.assertEqual(Gtk.PolicyType.NEVER, self.details.widget.get_policy()[0])
        notebook = next(
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        )
        for index in range(notebook.get_n_pages()):
            page = notebook.get_nth_page(index)
            self.assertLessEqual(page.measure(Gtk.Orientation.HORIZONTAL, -1)[0], 824)

    def test_desktop_shell_allocates_summary_and_utility_tabs_inside_main_pane(self):
        """All details tabs and the back action remain inside desktop client widths."""
        notebook = next(
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        )
        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.details.widget.get_policy()[0])
                for index in range(notebook.get_n_pages()):
                    notebook.set_current_page(index)
                    self.details.widget.allocate(main.get_width(), 700, -1, None)
                    page = notebook.get_nth_page(index)
                    self.assertLessEqual(page.get_width(), main.get_width())
                back = buttons(self.details.widget, "Назад")[0]
                visible, bounds = back.compute_bounds(main)
                self.assertTrue(visible)
                self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())

    def test_scoped_notebook_insets_and_distinct_section_titles(self):
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        notebook = next(n for n in descendants(self.details.widget) if isinstance(n, Gtk.Notebook))
        for width in (450, 1200):
            self.window.destroy()
            self.window = Gtk.Window()
            self._present_in_shell(width + 200)
            settle()
            self.assertTrue(notebook.has_css_class('details-notebook'))
            self.assertEqual(1, notebook.get_style_context().get_border().left)
            for index in range(notebook.get_n_pages()):
                notebook.set_current_page(index)
                settle()
                page = notebook.get_nth_page(index)
                self.assertEqual(16, page.get_style_context().get_padding().left)
                title = page.get_first_child()
                table = title.get_next_sibling()
                a, b = title.compute_bounds(self.window)[1], table.compute_bounds(self.window)[1]
                page_bounds = page.compute_bounds(self.window)[1]
                self.assertEqual(16, round(a.get_x() - page_bounds.get_x()))
                self.assertEqual(16, round(a.get_y() - page_bounds.get_y()))
                self.assertEqual(16, round(b.get_y() - a.get_y() - a.get_height()))
                self.assertTrue(title.has_css_class('details-tab-title'))
                for grid in [n for n in descendants(page) if n.has_css_class('details-grid')]:
                    self.assertEqual(0, grid.get_style_context().get_border().left)
                    self.assertEqual(0, grid.get_style_context().get_padding().left)

    def test_production_shaped_details_tables_fit_the_minimum_desktop_main_pane(self):
        """Five summary and six settlement columns remain reachable in an 824px pane."""
        summary = DataTable(
            ("Послуга", "Показники", "Тарифні позиції", "Розраховано", "Нараховано"),
            (DataRow((
                "Електроенергія", "Ніч: 4290 кВт·год\nДень: 10700 кВт·год",
                "Ніч: 2.16 грн\nДень: 4.32 грн", "1252.80 грн", "1252.80 грн",
            )),),
        )
        settlements = DataTable(
            ("Рахунок", "Зобов’язання", "Сплачено за період", "Зараховано з переплати", "Баланс після періоду", "Статус"),
            (DataRow((
                "Газ (Споживання)", "301.15 грн", "301.15 грн", "0.00 грн", "0.00 грн", "Сплачено",
            )),),
        )
        utility = UtilityDetailsTab(
            title="Електроенергія з двозонним лічильником",
            account_text="Особовий рахунок: 10000000000001",
            readings=summary,
            calculation=settlements,
            calculation_message=None,
            totals=(("Розраховано", "1252.80 грн"),),
        )
        self.details.show(DetailsScreen(
            period="2026-07",
            title="Деталі рахунків за Липень 2026",
            summary=summary,
            settlements=settlements,
            utilities=(utility,),
            back_label="Назад",
        ))
        main = self._present_in_shell(1024)
        notebook = next(
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        )
        for index in range(notebook.get_n_pages()):
            notebook.set_current_page(index)
            self.details.widget.allocate(main.get_width(), 700, -1, None)
            for grid in (
                widget for widget in descendants(notebook.get_nth_page(index))
                if isinstance(widget, Gtk.Grid)
            ):
                for label in labels(grid):
                    visible, bounds = label.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertGreaterEqual(bounds.get_x(), 0)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())


if __name__ == "__main__":
    unittest.main()

class GtkDetailsPresentationRegressionTests(unittest.TestCase):
    def test_heading_and_contiguous_cells(self):
        details = GtkDetails(RecordingDetailsCallbacks())
        details.show(maximal_details_screen())
        header = details._box.get_first_child()
        self.assertEqual(0, header.title.get_xalign())
        self.assertIs(header.get_first_child(), header.title)
        for grid in descendants(details.widget):
            if isinstance(grid, Gtk.Grid):
                self.assertEqual(0, grid.get_column_spacing())
                self.assertEqual(0, grid.get_row_spacing())
                for cell in labels(grid):
                    self.assertEqual(Gtk.Align.FILL, cell.get_halign())

    def test_first_notebook_focus_preserves_scroll_and_other_focus_reveals(self):
        from tests.gtk_form_style_conformance import settle
        screen = maximal_details_screen()
        screen = replace(screen, summary=replace(screen.summary, rows=screen.summary.rows * 40))
        details = GtkDetails(RecordingDetailsCallbacks())
        details.show(screen)
        window = Gtk.Window(default_width=760, default_height=500)
        window.set_child(details.widget)
        window.present()
        try:
            settle()
            notebook = next(n for n in descendants(details.widget) if isinstance(n, Gtk.Notebook))
            adjustment = details.widget.get_vadjustment()
            window.set_focus(None)
            adjustment.set_value(0)
            notebook.grab_focus()
            settle()
            self.assertEqual(0, adjustment.get_value())
            notebook.set_current_page(1)
            settle()
            self.assertEqual(0, adjustment.get_value())
            adjustment.set_value(300)
            notebook.set_current_page(0)
            settle()
            self.assertEqual(300, adjustment.get_value())
            back = buttons(details.widget, 'Назад')[0]
            back.grab_focus()
            settle()
            self.assertLess(adjustment.get_value(), 100)
        finally:
            window.destroy()

    def test_rebuild_releases_old_guard_and_descendant_focus_reveals(self):
        from tests.gtk_form_style_conformance import settle
        details = GtkDetails(RecordingDetailsCallbacks())
        screen = maximal_details_screen()
        screen = replace(screen, summary=replace(screen.summary, rows=screen.summary.rows * 40))
        details.show(screen)
        window = Gtk.Window(default_width=760, default_height=500)
        window.set_child(details.widget)
        window.present()
        try:
            settle()
            viewport = details.widget.get_child()
            for _ in range(3):
                notebook = next(n for n in descendants(details.widget) if isinstance(n, Gtk.Notebook))
                notebook.grab_focus()
                settle()
                self.assertFalse(viewport.get_scroll_to_focus())
                controllers = notebook.observe_controllers()
                old_focus = next(controllers.get_item(i) for i in range(controllers.get_n_items())
                                 if isinstance(controllers.get_item(i), Gtk.EventControllerFocus))
                details.show(screen)
                settle()
                self.assertIsNone(notebook.get_parent())
                current = next(n for n in descendants(details.widget) if isinstance(n, Gtk.Notebook))
                current.grab_focus()
                settle()
                old_focus.notify('is-focus')
                self.assertFalse(viewport.get_scroll_to_focus())
                entry = Gtk.Entry()
                current.get_nth_page(0).append(entry)
                settle()
                details.widget.get_vadjustment().set_value(0)
                entry.grab_focus()
                settle()
                self.assertTrue(viewport.get_scroll_to_focus())
                self.assertGreater(details.widget.get_vadjustment().get_value(), 0)
        finally:
            window.destroy()

    def test_failed_rebuild_preserves_focused_notebook_and_guard(self):
        from tests.gtk_form_style_conformance import settle
        details = GtkDetails(RecordingDetailsCallbacks())
        screen = maximal_details_screen()
        details.show(screen)
        window = Gtk.Window(default_width=760, default_height=500)
        window.set_child(details.widget)
        window.present()
        try:
            settle()
            notebook = next(n for n in descendants(details.widget) if isinstance(n, Gtk.Notebook))
            notebook.grab_focus()
            settle()
            malformed = replace(screen.utilities[0], totals=(cast(Any, ('broken',)),))
            with self.assertRaises(ValueError):
                details.show(replace(screen, utilities=(malformed,)))
            self.assertIs(notebook, next(n for n in descendants(details.widget) if isinstance(n, Gtk.Notebook)))
            self.assertTrue(notebook.has_focus())
            self.assertFalse(details.widget.get_child().get_scroll_to_focus())
        finally:
            window.destroy()
