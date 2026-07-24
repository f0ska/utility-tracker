# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import ExportForm, QuickReportScreen
from presentation.quick_report import QuickReportCard, QuickReportItem
from ui.reporting_forms import GtkExportForm, GtkQuickReport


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


def dropdowns(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.DropDown)
    ]


def quick_report_screen():
    return QuickReportScreen(
        period="2026-06",
        window_title="Швидкий звіт",
        title="Показники за Червень 2026",
        cards=(
            QuickReportCard(
                "Електрика",
                (
                    QuickReportItem(
                        "Реквізити + показники:",
                        "10000000000001 4210 10450",
                    ),
                ),
            ),
            QuickReportCard(
                "Газ & вода <без markup>",
                (
                    QuickReportItem(
                        "Особовий рахунок:",
                        "1000000002",
                    ),
                    QuickReportItem("", "1836"),
                ),
            ),
        ),
        copy_label="Копіювати",
        copied_label="Скопійовано",
    )


def export_form(**overrides):
    values = {
        "title": "Експорт",
        "prompt": "Оберіть період:",
        "periods": ("2026-04", "2026-05", "2026-06"),
        "default_start": "2026-04",
        "default_end": "2026-06",
        "format_text": "Формат: Excel (.xlsx)",
        "export_label": "Експортувати",
    }
    values.update(overrides)
    return ExportForm(**values)


class GtkReportingFormsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.window = Gtk.Window()

    def tearDown(self):
        self.window.destroy()

    def present(self, widget):
        self.window.set_child(widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def test_quick_report_renders_all_cards_and_plain_text(self):
        report = GtkQuickReport(quick_report_screen(), lambda _text: None)
        self.present(report.widget)

        text = [label.get_text() for label in labels(report.widget)]
        self.assertTrue({
            "Показники за Червень 2026",
            "Електрика",
            "Газ & вода <без markup>",
            "Реквізити + показники:",
            "10000000000001 4210 10450",
            "Особовий рахунок:",
            "1000000002",
            "1836",
        }.issubset(text))
        self.assertEqual(3, len(buttons(report.widget, "Копіювати")))

    def test_quick_report_copy_preserves_payload_and_updates_button(self):
        copied = []
        report = GtkQuickReport(quick_report_screen(), copied.append)
        self.present(report.widget)

        copy = buttons(report.widget, "Копіювати")[1]
        copy.emit("clicked")

        self.assertEqual(["1000000002"], copied)
        self.assertEqual("Скопійовано", copy.get_label())

    def test_empty_quick_report_is_still_renderable(self):
        screen = quick_report_screen()
        empty = QuickReportScreen(
            screen.period,
            screen.window_title,
            screen.title,
            (),
            screen.copy_label,
            screen.copied_label,
        )
        report = GtkQuickReport(empty, lambda _text: None)
        self.present(report.widget)

        self.assertEqual([], buttons(report.widget, "Копіювати"))

    def test_export_defaults_and_submission_preserve_selected_periods(self):
        submissions = []
        form = GtkExportForm(export_form(), submissions.append, lambda: None)
        self.present(form.widget)
        selections = dropdowns(form.widget)

        self.assertEqual(2, len(selections))
        self.assertEqual("2026-04", selections[0].get_selected_item().get_string())
        self.assertEqual("2026-06", selections[1].get_selected_item().get_string())

        selections[0].set_selected(1)
        selections[1].set_selected(1)
        buttons(form.widget, "Експортувати")[0].emit("clicked")

        self.assertEqual(1, len(submissions))
        self.assertEqual("2026-05", submissions[0].start_period)
        self.assertEqual("2026-05", submissions[0].end_period)

    def test_export_renders_copy_and_cancel_callback(self):
        cancel_count = 0

        def cancel():
            nonlocal cancel_count
            cancel_count += 1

        form = GtkExportForm(export_form(), lambda _command: None, cancel)
        self.present(form.widget)
        text = {label.get_text() for label in labels(form.widget)}

        self.assertTrue({
            "Оберіть період:",
            "Початковий місяць:",
            "Кінцевий місяць:",
            "Формат: Excel (.xlsx)",
        }.issubset(text))
        buttons(form.widget, "Скасувати")[0].emit("clicked")
        self.assertEqual(1, cancel_count)

    def test_invalid_export_period_invariants_fail_before_render(self):
        invalid_forms = (
            (export_form(periods=()), "no periods"),
            (
                export_form(periods=("2026-06", "2026-06")),
                "duplicate periods",
            ),
            (
                export_form(default_start="2025-01"),
                "defaults are not available",
            ),
            (
                export_form(
                    default_start="2026-06",
                    default_end="2026-04",
                ),
                "default range is reversed",
            ),
        )

        for form, message in invalid_forms:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    GtkExportForm(form, lambda _command: None, lambda: None)


if __name__ == "__main__":
    unittest.main()
