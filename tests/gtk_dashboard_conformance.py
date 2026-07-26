# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    ActionKey,
    ActionTone,
    DashboardAction,
    DashboardCard,
    DashboardScreen,
)
from tests.parity.dashboard_cases import (
    EXPECTED_DASHBOARD_ACTION_CALLS,
    RecordingDashboardCallbacks,
    StubDashboardWorkflow,
    empty_dashboard_screen,
    maximal_dashboard_screen,
    status_tone_dashboard_screen,
)
from ui.dashboard import GtkDashboard


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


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


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


class GtkDashboardConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = StubDashboardWorkflow(maximal_dashboard_screen())
        self.callbacks = RecordingDashboardCallbacks()
        self.dashboard = GtkDashboard(self.workflow, self.callbacks)
        self.dashboard.refresh()

    def test_maximal_screen_renders_sections_styles_and_all_actions(self):
        text = {label.get_text() for label in labels(self.dashboard.widget)}
        self.assertTrue({
            "Увага",
            "Є борг",
            "Дані",
            "Все добре",
            "Поточний стан",
            "Газ",
            "Показник: 123",
            "Особовий рахунок: ABC",
            "Борг рахунку: 1.00 грн",
            "Не сплачено",
        }.issubset(text))

        widgets = list(descendants(self.dashboard.widget))
        self.assertTrue(any(
            widget.has_css_class("reminder-banner")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("reminder-banner-info")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("status-badge-unpaid")
            for widget in widgets
        ))
        for tone in ("secondary", "success", "warning"):
            self.assertTrue(any(
                widget.has_css_class(f"btn-{tone}")
                for widget in widgets
            ))

        buttons(self.dashboard.widget, "Швидкий звіт")[0].emit("clicked")
        buttons(self.dashboard.widget, "Детально")[0].emit("clicked")
        for key in (
            ActionKey.BILLED,
            ActionKey.PAY,
            ActionKey.SKIP,
            ActionKey.CANCEL_SKIP,
            ActionKey.CANCEL_PAYMENT,
        ):
            buttons(self.dashboard.widget, key.value)[0].emit("clicked")

        self.assertEqual(("report", "2026-06"), self.callbacks.calls[0])
        self.assertEqual(("details", "2026-06"), self.callbacks.calls[1])
        self.assertEqual(
            EXPECTED_DASHBOARD_ACTION_CALLS,
            self.callbacks.calls[2:],
        )

    def test_selectable_and_copyable_are_independent(self):
        checks = [
            child for child in descendants(self.dashboard.widget)
            if isinstance(child, Gtk.CheckButton)
        ]
        copy_buttons = [
            button for button in buttons(self.dashboard.widget)
            if button.get_tooltip_text() == "Копіювати суму"
        ]

        self.assertTrue(checks[0].get_sensitive())
        self.assertFalse(copy_buttons[0].get_sensitive())
        self.assertFalse(checks[1].get_sensitive())
        self.assertTrue(copy_buttons[1].get_sensitive())

        copy_buttons[1].emit("clicked")
        self.assertEqual(
            [("copy", Decimal("12.50"))],
            self.callbacks.calls,
        )

    def test_all_status_tones_are_preserved(self):
        self.workflow.screen = status_tone_dashboard_screen()
        self.dashboard.refresh()
        widgets = list(descendants(self.dashboard.widget))
        for tone in ("neutral", "paid", "prepaid", "unpaid", "warning"):
            self.assertTrue(any(
                widget.has_css_class(f"status-badge-{tone}")
                for widget in widgets
            ))

    def test_selection_uses_groups_and_refresh_clears_stale_state(self):
        checks = [
            child for child in descendants(self.dashboard.widget)
            if isinstance(child, Gtk.CheckButton)
        ]
        checks[0].set_active(True)
        checks[3].set_active(True)
        self.assertFalse(checks[0].get_active())
        total = next(
            label for label in labels(self.dashboard.widget)
            if "Разом:" in label.get_text()
        )
        self.assertIn("7.25 грн", total.get_text())
        self.assertIn("(1)", total.get_text())

        checks[2].set_active(True)
        self.assertIn("12.25 грн", total.get_text())
        self.assertIn("(2)", total.get_text())

        self.workflow.screen = empty_dashboard_screen()
        self.dashboard.refresh()

        text = {label.get_text() for label in labels(self.dashboard.widget)}
        self.assertIn("Немає даних", text)
        self.assertNotIn("Газ", text)

    def test_unknown_selection_policy_fails_fast(self):
        screen = maximal_dashboard_screen()
        self.workflow.screen = DashboardScreen(
            period=screen.period,
            title=screen.title,
            reminders=screen.reminders,
            cards=screen.cards,
            show_quick_report=screen.show_quick_report,
            show_details=screen.show_details,
            empty_message=screen.empty_message,
            selection_policy="unknown",
            selection_summary_label=screen.selection_summary_label,
        )

        with self.assertRaisesRegex(
            ValueError,
            "Unsupported dashboard selection policy",
        ):
            self.dashboard.refresh()

    def test_action_owned_by_another_screen_fails_during_render(self):
        screen = maximal_dashboard_screen()
        card = screen.cards[0]
        invalid_card = DashboardCard(
            service_key=card.service_key,
            title=card.title,
            description=card.description,
            account_number=card.account_number,
            account_balance_display=card.account_balance_display,
            status_label=card.status_label,
            status_tone=card.status_tone,
            amounts=card.amounts,
            actions=(
                DashboardAction(
                    ActionKey.DETAILS,
                    "Детально",
                    ActionTone.SECONDARY,
                ),
            ),
        )
        self.workflow.screen = DashboardScreen(
            period=screen.period,
            title=screen.title,
            reminders=screen.reminders,
            cards=(invalid_card,),
            show_quick_report=screen.show_quick_report,
            show_details=screen.show_details,
            empty_message=screen.empty_message,
            selection_policy=screen.selection_policy,
            selection_summary_label=screen.selection_summary_label,
        )

        with self.assertRaisesRegex(ValueError, "Unsupported dashboard action"):
            self.dashboard.refresh()


if __name__ == "__main__":
    unittest.main()
