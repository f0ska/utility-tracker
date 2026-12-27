# pyright: reportMissingImports=false

import unittest
from typing import Any, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import QuickReportScreen
from gtk_ui.reporting_forms import GtkExportForm, GtkQuickReport
from tests.parity.reporting_cases import export_form, quick_report_screen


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
        from gi.repository import Gdk

        from gtk_ui.dialogs import ModalWindow
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle

        # The height of the styled button decides how GTK breaks the value beside it.
        install_application_styles(Gdk.Display.get_default())
        report = GtkQuickReport(quick_report_screen(), lambda _text: None)
        dialog = ModalWindow("Звіт", self.window)
        self.addCleanup(dialog.destroy)
        dialog.add_view(report)
        dialog.present()
        settle()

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
        copies = buttons(report.widget, "Копіювати")
        self.assertEqual(3, len(copies))
        self.assertIs(copies[0], dialog.get_focus())
        values = [label for label in labels(report.widget) if label.get_selectable()]
        self.assertEqual([1, 1, 1], [value.get_layout().get_line_count() for value in values])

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
        self.assertTrue(all(control.has_css_class("compact-dropdown") for control in selections))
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

    def test_export_modal_uses_shared_gutters_and_action_spacing(self):
        form = GtkExportForm(export_form(), lambda _command: None, lambda: None)
        self.assertEqual(20, form._page.body.get_margin_start())
        self.assertEqual(20, form._page.body.get_margin_end())
        actions = next(
            child for child in descendants(form.widget)
            if child.has_css_class("form-actions") and buttons(child, "Експортувати")
        )
        self.assertGreaterEqual(actions.get_margin_top(), 16)

    def test_production_export_initial_geometry(self):
        from composition import DesktopApplication
        from composition.gtk_application import UtilityTrackerApp
        from composition.launch import WorkspaceLaunch
        from tests.gtk_form_standardization_conformance import initial_modal_geometry
        from tests.gtk_form_style_conformance import settle
        from tests.parity.household_cases import HouseholdCases

        fixture = HouseholdCases()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(fixture.workflow)))
        app.win = Gtk.Window()
        self.addCleanup(app.win.destroy)
        before = set(cast(Any, Gtk.Window).get_toplevels())
        app.open_history_export()
        window = next(window for window in cast(Any, Gtk.Window).get_toplevels() if window not in before)
        self.addCleanup(window.destroy)
        settle()
        self.assertTrue(initial_modal_geometry(self, window))

    def test_production_messages_and_report_fit_long_content(self):
        from dataclasses import replace

        from gtk_ui.actions import show_acknowledgement
        from gtk_ui.dialogs import ModalWindow
        from tests.gtk_form_style_conformance import settle

        self.window.set_default_size(1024, 700)
        self.window.present()
        settle()
        before = set(cast(Any, Gtk.Window).get_toplevels())
        show_acknowledgement("Повідомлення", "Збережено", "success", self.window)
        message, = set(cast(Any, Gtk.Window).get_toplevels()) - before
        self.addCleanup(message.destroy)
        settle()
        self.assertLess(message.get_height(), 160)

        screen = quick_report_screen()
        card = screen.cards[0]
        payload = "0123456789" * 320
        screen = replace(screen, cards=(replace(card, items=(replace(card.items[0], text=payload),)),))
        copied: list[str] = []
        report = GtkQuickReport(screen, copied.append)
        dialog = ModalWindow("Звіт", self.window)
        self.addCleanup(dialog.destroy)
        dialog.get_content_area().append(report.widget)
        dialog.present()
        settle()
        self.assertGreater(dialog.get_width(), message.get_width())
        self.assertLessEqual(dialog.get_width(), self.window.get_width() - 48)
        self.assertLessEqual(dialog.get_height(), self.window.get_height() - 48)
        scroll, = [child for child in descendants(dialog) if isinstance(child, Gtk.ScrolledWindow)]
        self.assertFalse(scroll.get_hscrollbar().get_mapped())
        horizontal = scroll.get_hadjustment()
        self.assertLessEqual(horizontal.get_upper(), horizontal.get_page_size())
        adjustment = scroll.get_vadjustment()
        self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
        copy, = buttons(dialog, screen.copy_label)
        copy.emit("clicked")
        self.assertEqual([payload], copied)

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
