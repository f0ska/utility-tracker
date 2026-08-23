# pyright: reportMissingImports=false

import unittest
from dataclasses import replace
from typing import Any, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    DataRow,
    DataTable,
    DetailsScreen,
    UtilityDetailsTab,
)
from tests.parity.details_cases import (
    RecordingDetailsCallbacks,
    maximal_details_screen,
)
from ui.details import GtkDetails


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
        self.assertTrue(all(grid.get_row_spacing() >= 8 for grid in grids))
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
