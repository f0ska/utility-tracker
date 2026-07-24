# pyright: reportMissingImports=false

import unittest
from dataclasses import replace
from typing import Any, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    DataRow,
    DataTable,
    DetailsScreen,
    RowRole,
    UtilityDetailsTab,
)
from ui.details import GtkDetails


class RecordingDetailsCallbacks:
    def __init__(self):
        self.calls = []

    def close_details(self):
        self.calls.append(("close",))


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


def details_screen(title="Деталі за Червень & <2026>"):
    summary = DataTable(
        ("Послуга", "Сума"),
        (
            DataRow(("Газ", "100.00 грн")),
            DataRow(("Разом", "100.00 грн"), RowRole.TOTAL),
        ),
    )
    settlements = DataTable(
        ("Рахунок", "Сплачено", "Баланс"),
        (
            DataRow(("Газ", "80.00 грн", "-20.00 грн")),
        ),
    )
    readings = DataTable(
        ("Канал", "Поточний", "Спожито"),
        (
            DataRow(("День", "10450", "10")),
        ),
    )
    calculation = DataTable(
        ("Складова", "Тариф", "Сума"),
        (
            DataRow(("Енергія", "4.32", "43.20 грн")),
        ),
    )
    return DetailsScreen(
        period="2026-06",
        title=title,
        summary=summary,
        settlements=settlements,
        utilities=(
            UtilityDetailsTab(
                title="Електрика",
                account_text="Особовий рахунок: ELEC-1",
                readings=readings,
                calculation=calculation,
                calculation_message=None,
                totals=(
                    ("Розраховано", "43.20 грн"),
                    ("Сплачено", "40.00 грн"),
                ),
            ),
            UtilityDetailsTab(
                title="Сміття",
                account_text=None,
                readings=None,
                calculation=None,
                calculation_message="Нараховується компанією",
                totals=(("Нараховано", "50.00 грн"),),
            ),
        ),
        back_label="Назад",
    )


class GtkDetailsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.callbacks = RecordingDetailsCallbacks()
        self.details = GtkDetails(self.callbacks)
        self.details.show(details_screen())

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
        self.details.show(details_screen(title="Оновлені деталі"))

        text = {label.get_text() for label in labels(self.details.widget)}
        self.assertIn("Оновлені деталі", text)
        self.assertNotIn("Деталі за Червень & <2026>", text)
        notebooks = [
            widget for widget in descendants(self.details.widget)
            if isinstance(widget, Gtk.Notebook)
        ]
        self.assertEqual(1, len(notebooks))

    def test_failed_render_preserves_the_previous_screen(self):
        screen = details_screen(title="Некоректні деталі")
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


if __name__ == "__main__":
    unittest.main()
