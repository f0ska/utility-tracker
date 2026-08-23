# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from application.desktop_contract import (
    ActionKey,
    ActionTone,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
    StatusTone,
)
from tests.parity.history_cases import (
    RecordingHistoryCallbacks,
    StubHistoryWorkflow,
    empty_history_screen,
    maximal_history_screen,
)
from ui.history import GtkHistory


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def buttons(widget, label=None):
    matches = [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
    ]
    if label is not None:
        matches = [
            button for button in matches
            if button.get_label() == label
        ]
    return matches


class GtkHistoryConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = StubHistoryWorkflow(maximal_history_screen())
        self.callbacks = RecordingHistoryCallbacks()
        self.history = GtkHistory(self.workflow, self.callbacks)
        self.history.refresh()
        self.window = Gtk.Window()

    def tearDown(self):
        self.window.destroy()

    def _present_in_shell(self, shell_width):
        page = self.history.widget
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

    def test_maximal_screen_renders_periods_summaries_and_styles(self):
        text = {label.get_text() for label in labels(self.history.widget)}
        self.assertTrue({
            "Історія платежів",
            "Червень 2026",
            "Травень 2026",
            "Сплачено: <123.45> & грн",
            "Сплачено: 0.00 грн",
        }.issubset(text))
        for tone in StatusTone:
            self.assertIn(
                f"Послуга <{tone.value}>: Статус & {tone.value}",
                text,
            )

        widgets = list(descendants(self.history.widget))
        self.assertTrue(any(
            widget.has_css_class("card")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("btn-secondary")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("btn-warning")
            for widget in widgets
        ))

    def test_export_details_and_disabled_action_contract(self):
        buttons(self.history.widget, "Експорт")[0].emit("clicked")
        buttons(self.history.widget, "Детально")[0].emit("clicked")
        disabled = buttons(self.history.widget, "Недоступно")[0]

        self.assertFalse(disabled.get_sensitive())
        self.assertEqual("Немає деталей", disabled.get_tooltip_text())
        disabled.emit("clicked")
        self.assertEqual([
            ("export",),
            ("details", "2026-06"),
        ], self.callbacks.calls)

    def test_refresh_replaces_stale_periods_with_empty_message(self):
        self.workflow.screen = empty_history_screen()

        self.history.refresh()

        text = {label.get_text() for label in labels(self.history.widget)}
        self.assertIn("Історія порожня", text)
        self.assertNotIn("Червень 2026", text)

    def test_action_owned_by_another_screen_fails_during_render(self):
        screen = maximal_history_screen()
        period = screen.periods[0]
        invalid_period = HistoryPeriod(
            period=period.period,
            title=period.title,
            paid_total_display=period.paid_total_display,
            services=period.services,
            actions=(
                HistoryAction(
                    ActionKey.PAY,
                    "Сплатити",
                    ActionTone.SUCCESS,
                ),
            ),
        )
        self.workflow.screen = HistoryScreen(
            title=screen.title,
            periods=(invalid_period,),
            empty_message=None,
            export_label=screen.export_label,
        )

        with self.assertRaisesRegex(ValueError, "Unsupported history action"):
            self.history.refresh()
        self.assertIn(
            "Червень 2026",
            {label.get_text() for label in labels(self.history.widget)},
        )

    def test_service_summaries_wrap_and_scroll_content_has_bottom_breathing_room(self):
        """Long service summaries must wrap predictably and not meet the viewport edge."""
        summary_grids = [
            widget for widget in descendants(self.history.widget)
            if isinstance(widget, Gtk.Grid)
            and widget.has_css_class("history-summaries-grid")
        ]
        self.assertTrue(summary_grids)
        self.assertGreaterEqual(self.history._box.get_margin_bottom(), 24)

    def test_service_summary_labels_have_bounded_localized_wrapping(self):
        """A long localized status must wrap inside a predictable summary column."""
        grid = next(
            widget for widget in descendants(self.history.widget)
            if isinstance(widget, Gtk.Grid)
            and widget.has_css_class("history-summaries-grid")
        )
        summary_labels = labels(grid)
        self.assertTrue(summary_labels)
        self.assertTrue(all(label.get_wrap() for label in summary_labels))
        self.assertTrue(all(
            label.get_wrap_mode() is Pango.WrapMode.WORD_CHAR
            for label in summary_labels
        ))
        self.assertTrue(all(
            1 <= label.get_size_request()[0] <= 320
            for label in summary_labels
        ))

    def test_desktop_history_summaries_are_left_anchored_with_moderate_gaps(self):
        """Summary columns begin at the content edge instead of opposite-edge distribution."""
        grid = next(
            widget for widget in descendants(self.history.widget)
            if isinstance(widget, Gtk.Grid)
            and widget.has_css_class("history-summaries-grid")
        )
        self.assertEqual(Gtk.Align.START, grid.get_halign())
        self.assertGreaterEqual(grid.get_column_spacing(), 12)
        self.assertLessEqual(grid.get_column_spacing(), 24)

    def test_desktop_history_pairs_summaries_in_a_compact_left_anchored_grid(self):
        """Five services occupy two ordered columns and a final left-aligned third row."""
        grid = next(
            widget for widget in descendants(self.history.widget)
            if isinstance(widget, Gtk.Grid)
            and widget.has_css_class("history-summaries-grid")
        )
        self.assertEqual(Gtk.Align.START, grid.get_halign())
        self.assertGreaterEqual(grid.get_column_spacing(), 12)
        self.assertLessEqual(grid.get_column_spacing(), 24)
        self.assertGreaterEqual(grid.get_row_spacing(), 6)
        self.assertLessEqual(grid.get_row_spacing(), 16)

        summary_labels = [
            child for child in children(grid)
            if isinstance(child, Gtk.Label)
        ]
        self.assertEqual(5, len(summary_labels))
        self.assertEqual(
            [(0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 1, 1), (1, 1, 1, 1), (0, 2, 1, 1)],
            [grid.query_child(label) for label in summary_labels],
        )

        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertLess(grid.get_width(), main.get_width())
                self.assertLessEqual(grid.get_width(), 520)

    def test_desktop_shell_allocates_history_cards_inside_main_pane(self):
        """History keeps vertical-only scrolling at the two supported desktop widths."""
        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.history.widget.get_policy()[0])
                for button in buttons(self.history.widget, "Детально"):
                    visible, bounds = button.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())


if __name__ == "__main__":
    unittest.main()
