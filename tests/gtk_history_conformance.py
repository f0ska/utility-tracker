# pyright: reportMissingImports=false

import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    ActionKey,
    ActionTone,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)
from ui.history import GtkHistory


class StubHistoryWorkflow:
    def __init__(self, screen):
        self.screen = screen

    def history(self):
        return self.screen


class RecordingHistoryCallbacks:
    def __init__(self):
        self.calls = []

    def open_history_details(self, period):
        self.calls.append(("details", period))

    def open_history_export(self):
        self.calls.append(("export",))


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


def maximal_screen():
    summaries = tuple(
        HistoryServiceSummary(
            f"Послуга <{tone.value}>",
            f"Статус & {tone.value}",
            tone,
        )
        for tone in StatusTone
    )
    return HistoryScreen(
        title="Історія платежів",
        periods=(
            HistoryPeriod(
                period="2026-06",
                title="Червень 2026",
                paid_total_display="<123.45> & грн",
                services=summaries,
                actions=(
                    HistoryAction(
                        ActionKey.DETAILS,
                        "Детально",
                        ActionTone.SECONDARY,
                    ),
                ),
            ),
            HistoryPeriod(
                period="2026-05",
                title="Травень 2026",
                paid_total_display="0.00 грн",
                services=(),
                actions=(
                    HistoryAction(
                        ActionKey.DETAILS,
                        "Недоступно",
                        ActionTone.WARNING,
                        enabled=False,
                        disabled_reason="Немає деталей",
                    ),
                ),
            ),
        ),
        empty_message=None,
        export_label="Експорт",
    )


class GtkHistoryConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = StubHistoryWorkflow(maximal_screen())
        self.callbacks = RecordingHistoryCallbacks()
        self.history = GtkHistory(self.workflow, self.callbacks)
        self.history.refresh()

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
        self.workflow.screen = HistoryScreen(
            title="Історія платежів",
            periods=(),
            empty_message="Історія порожня",
            export_label="Експорт",
        )

        self.history.refresh()

        text = {label.get_text() for label in labels(self.history.widget)}
        self.assertIn("Історія порожня", text)
        self.assertNotIn("Червень 2026", text)

    def test_action_owned_by_another_screen_fails_during_render(self):
        screen = maximal_screen()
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


if __name__ == "__main__":
    unittest.main()
