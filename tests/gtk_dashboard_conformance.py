# pyright: reportMissingImports=false

import unittest
from dataclasses import replace
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    ActionKey,
    ActionTone,
    DashboardAction,
    DashboardAmount,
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
from ui.form_style import Adw
from ui.styles import CSS_STYLE, install_application_styles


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


def children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def css_rule(selector):
    return CSS_STYLE.split(selector, 1)[1].split("}", 1)[0]


class GtkDashboardConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()
        install_application_styles(Gtk.Window().get_display())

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
            if button.has_css_class("amount-copy-control")
        ]
        unavailable_controls = [
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-copy-unavailable")
        ]

        self.assertTrue(checks[0].get_sensitive())
        self.assertFalse(checks[1].get_sensitive())
        self.assertTrue(copy_buttons[0].get_sensitive())
        self.assertTrue(unavailable_controls)
        self.assertTrue(all(
            not isinstance(control, Gtk.Button)
            for control in unavailable_controls
        ))

        copy_buttons[0].emit("clicked")
        self.assertEqual(
            [("copy", Decimal("12.50"))],
            self.callbacks.calls,
        )

    def test_cards_keep_common_surface_and_fill_alignment(self):
        """Responsive cards keep their shared surface and fill allocated columns."""
        screen = maximal_dashboard_screen()
        self.workflow.screen = replace(
            screen,
            cards=(screen.cards[0], screen.cards[0], screen.cards[0]),
        )
        self.dashboard.refresh()
        grid = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("dashboard-cards")
        )

        cards = [
            widget for widget in descendants(grid)
            if widget.has_css_class("dashboard-card")
        ]
        self.assertGreaterEqual(len(cards), 3)
        odd_card = cards[-1]
        self.assertTrue(odd_card.get_hexpand())
        self.assertEqual(Gtk.Align.FILL, odd_card.get_halign())

    def test_amount_rows_use_a_flat_combined_copy_affordance(self):
        """Copyable amounts combine their value and discoverable inline copy action."""
        amount_rows = [
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
        ]
        self.assertTrue(amount_rows)
        self.assertTrue(all(isinstance(row, Gtk.Grid) for row in amount_rows))

        standalone_copy_buttons = [
            button for button in buttons(self.dashboard.widget)
            if button.get_tooltip_text() == "Копіювати суму"
            and button.has_css_class("copy-amount-button")
        ]
        self.assertEqual([], standalone_copy_buttons)
        copy_controls = [
            button for button in buttons(self.dashboard.widget)
            if button.has_css_class("amount-copy-control")
        ]
        self.assertTrue(copy_controls)
        enabled_copy = next(control for control in copy_controls if control.get_sensitive())
        self.assertEqual("Копіювати суму", enabled_copy.get_tooltip_text())
        self.assertIn("12.50 грн", {label.get_text() for label in labels(enabled_copy)})
        self.assertTrue(any(
            isinstance(widget, Gtk.Image)
            for widget in descendants(enabled_copy)
        ))
        enabled_copy.emit("clicked")
        self.assertEqual([("copy", Decimal("12.50"))], self.callbacks.calls)

    def test_amount_row_gesture_ignores_copy_control_but_toggles_non_copy_area(self):
        """A pointer release over Copy must not bubble into the row checkbox toggle."""
        row = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
            and "Інший рахунок:" in {label.get_text() for label in labels(widget)}
        )
        check = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.CheckButton)
        )
        copy = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.Button)
            and widget.has_css_class("amount-copy-control")
        )
        title = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.Label)
            and widget.get_text() == "Інший рахунок:"
        )
        controllers = row.observe_controllers()
        row_click = next(
            controllers.get_item(index)
            for index in range(controllers.get_n_items())
            if isinstance(controllers.get_item(index), Gtk.GestureClick)
        )

        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            copy_visible, copy_bounds = copy.compute_bounds(row)
            title_visible, title_bounds = title.compute_bounds(row)
            self.assertTrue(copy_visible)
            self.assertTrue(title_visible)

            copy.emit("clicked")
            row_click.emit(
                "released",
                1,
                copy_bounds.get_x() + copy_bounds.get_width() / 2,
                copy_bounds.get_y() + copy_bounds.get_height() / 2,
            )
            self.assertFalse(check.get_active())
            self.assertEqual([("copy", Decimal("5.00"))], self.callbacks.calls)

            row_click.emit(
                "released",
                1,
                title_bounds.get_x() + title_bounds.get_width() / 2,
                title_bounds.get_y() + title_bounds.get_height() / 2,
            )
            self.assertTrue(check.get_active())
        finally:
            window.destroy()

    def test_amount_row_gesture_ignores_native_checkbox_release(self):
        """A native checkbox click must not be toggled again by its parent row gesture."""
        row = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
            and "Інший рахунок:" in {label.get_text() for label in labels(widget)}
        )
        check = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.CheckButton)
        )
        controllers = row.observe_controllers()
        row_click = next(
            controllers.get_item(index)
            for index in range(controllers.get_n_items())
            if isinstance(controllers.get_item(index), Gtk.GestureClick)
        )
        state_changes = []
        check.connect("toggled", lambda button: state_changes.append(button.get_active()))

        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            visible, bounds = check.compute_bounds(row)
            self.assertTrue(visible)

            self.assertTrue(check.activate())
            row_click.emit(
                "released",
                1,
                bounds.get_x() + bounds.get_width() / 2,
                bounds.get_y() + bounds.get_height() / 2,
            )

            self.assertTrue(check.get_active())
            self.assertEqual([True], state_changes)
        finally:
            window.destroy()

    def test_amount_copy_control_preserves_normal_row_height(self):
        """Inline copying must not make the amount row taller than checkbox rhythm."""
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        from gi.repository import GLib
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        for row in (
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
        ):
            check = next(
                widget for widget in descendants(row)
                if isinstance(widget, Gtk.CheckButton)
            )
            control = next(
                widget for widget in descendants(row)
                if widget.has_css_class("amount-copy-control")
            )
            self.assertLessEqual(control.get_height(), check.get_height() + 4)
            self.assertLessEqual(row.get_height(), check.get_height() + 8)
        window.destroy()

    def test_amount_row_hover_emphasizes_content_without_background_block(self):
        """Hover keeps the card surface clean while exposing interactive emphasis."""
        hover_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable):hover .value-label,\n"
            ".amount-row:not(.amount-row-unavailable):hover .bold-value"
        )
        self.assertNotIn("background-color", hover_rule)
        self.assertIn("color: @theme_fg_color", hover_rule)
        self.assertIn(
            ".amount-row:not(.amount-row-unavailable):hover checkbutton",
            CSS_STYLE,
        )

    def test_amount_copy_icon_is_muted_until_hover_or_keyboard_focus(self):
        """The inline icon must be subdued at rest but clearer on intentional discovery."""
        control = next(
            button for button in buttons(self.dashboard.widget)
            if button.has_css_class("amount-copy-control")
        )
        icon = next(
            widget for widget in descendants(control)
            if isinstance(widget, Gtk.Image)
        )
        self.assertTrue(icon.has_css_class("amount-copy-icon"))
        self.assertIn("opacity: 0.55", css_rule(
            "button.amount-copy-control .amount-copy-icon"
        ))
        discovered_icon_rule = css_rule(
            "button.amount-copy-control:hover .amount-copy-icon,\n"
            "button.amount-copy-control:focus-visible .amount-copy-icon"
        )
        self.assertIn("opacity: 0.9", discovered_icon_rule)
        self.assertIn("color: @theme_fg_color", css_rule(
            "button.amount-copy-control .bold-value"
        ))

    def test_copy_affordance_hover_and_focus_stay_neutral_while_icon_clarifies(self):
        """Copy discovery must not repaint an amount action in the application accent."""
        interaction_rule = css_rule(
            "button.amount-copy-control:hover,\n"
            "button.amount-copy-control:focus-visible"
        )
        self.assertIn("background-color: transparent", interaction_rule)
        self.assertIn("color: @theme_fg_color", interaction_rule)
        self.assertNotIn("@theme_selected_bg_color", interaction_rule)
        focus_rule = CSS_STYLE.rsplit(
            "button.amount-copy-control:focus-visible {", 1
        )[1].split("}", 1)[0]
        self.assertIn("outline: 1px solid alpha(@theme_fg_color, 0.5)", focus_rule)
        self.assertNotIn("@theme_selected_bg_color", focus_rule)

    def test_selectable_noncopyable_amount_clicks_through_and_stays_readable(self):
        """A noncopyable amount remains a normal selectable row, not an insensitive action."""
        row = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
            and "Розраховано:" in {label.get_text() for label in labels(widget)}
        )
        check = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.CheckButton)
        )
        copy = next(
            widget for widget in descendants(row)
            if widget.has_css_class("amount-copy-control")
            and widget.has_css_class("amount-copy-unavailable")
        )
        controllers = row.observe_controllers()
        row_click = next(
            controllers.get_item(index)
            for index in range(controllers.get_n_items())
            if isinstance(controllers.get_item(index), Gtk.GestureClick)
        )

        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            visible, bounds = copy.compute_bounds(row)
            self.assertTrue(visible)
            row_click.emit(
                "released",
                1,
                bounds.get_x() + bounds.get_width() / 2,
                bounds.get_y() + bounds.get_height() / 2,
            )
            self.assertTrue(check.get_active())
        finally:
            window.destroy()

        self.assertTrue(copy.has_css_class("amount-copy-unavailable"))
        unavailable_rule = css_rule(
            ".amount-copy-control.amount-copy-unavailable,\n"
            ".amount-copy-control.amount-copy-unavailable:hover,\n"
            ".amount-copy-control.amount-copy-unavailable:focus-visible"
        )
        self.assertIn("color: @theme_fg_color", unavailable_rule)
        self.assertIn("opacity: 1", unavailable_rule)

    def test_noncopyable_amount_has_an_explicit_no_hover_visual_contract(self):
        """Unavailable amount controls need a class-scoped no-hover style, not GTK defaults."""
        unavailable_rule = css_rule(
            ".amount-copy-control.amount-copy-unavailable,\n"
            ".amount-copy-control.amount-copy-unavailable:hover,\n"
            ".amount-copy-control.amount-copy-unavailable:focus-visible"
        )
        self.assertIn("background-color: transparent", unavailable_rule)
        self.assertNotIn("@theme_selected_bg_color", unavailable_rule)

    def test_copyable_amount_has_an_explicit_action_accessible_name(self):
        """Screen readers must announce copying as an action together with its amount."""
        copy = next(
            button for button in buttons(self.dashboard.widget)
            if button.get_tooltip_text() == "Копіювати суму"
            and button.get_sensitive()
        )
        self.assertEqual(Gtk.AccessibleRole.BUTTON, copy.get_accessible_role())
        self.assertEqual("Копіювати суму", copy.get_tooltip_text())
        self.assertIn("12.50 грн", {label.get_text() for label in labels(copy)})

        class RecordingAccessible:
            def __init__(self):
                self.properties = None
                self.values = None

            def update_property(self, properties, values):
                self.properties = properties
                self.values = values

        target = RecordingAccessible()
        GtkDashboard._set_copy_accessible_label(target, "12.50 грн")
        self.assertEqual(
            [Gtk.AccessibleProperty.LABEL],
            target.properties,
        )
        self.assertEqual(["Копіювати суму: 12.50 грн"], target.values)

    def test_noncopyable_amounts_do_not_advertise_copying(self):
        """Only an actual copy action may expose copy icon, tooltip, or button semantics."""
        copyable = next(
            button for button in buttons(self.dashboard.widget)
            if button.has_css_class("amount-copy-control")
            and button.get_sensitive()
        )
        self.assertEqual("Копіювати суму", copyable.get_tooltip_text())
        self.assertEqual(Gtk.AccessibleRole.BUTTON, copyable.get_accessible_role())
        self.assertTrue(any(
            isinstance(widget, Gtk.Image)
            for widget in descendants(copyable)
        ))

        screen = maximal_dashboard_screen()
        unavailable = DashboardAmount(
            "missing",
            "Недоступно",
            None,
            "— грн",
            False,
            False,
            "gas",
        )
        card = replace(
            screen.cards[0],
            amounts=(screen.cards[0].amounts[0], unavailable),
        )
        self.workflow.screen = replace(screen, cards=(card,))
        self.dashboard.refresh()

        rows = {
            next(label.get_text() for label in labels(row)
                 if label.get_text().endswith(":")): row
            for row in descendants(self.dashboard.widget)
            if row.has_css_class("amount-row")
        }
        selectable_display = next(
            widget for widget in descendants(rows["Розраховано:"])
            if widget.has_css_class("amount-copy-control")
        )
        self.assertIn(
            "10.00 грн",
            {label.get_text() for label in labels(rows["Розраховано:"])},
        )
        self.assertEqual(None, selectable_display.get_tooltip_text())
        self.assertNotEqual(
            Gtk.AccessibleRole.BUTTON,
            selectable_display.get_accessible_role(),
        )
        self.assertFalse(any(
            isinstance(widget, (Gtk.Button, Gtk.Image))
            for widget in descendants(selectable_display)
        ))

        unavailable_row = rows["Недоступно:"]
        self.assertNotIn("— грн", {label.get_text() for label in labels(unavailable_row)})
        self.assertFalse(any(
            widget.has_css_class("amount-copy-control")
            or isinstance(widget, (Gtk.Button, Gtk.Image))
            for widget in descendants(unavailable_row)
        ))

        selectable_row = rows["Розраховано:"]
        selectable_check = next(
            widget for widget in descendants(selectable_row)
            if isinstance(widget, Gtk.CheckButton)
        )
        display_control = next(
            widget for widget in descendants(selectable_row)
            if widget.has_css_class("amount-copy-control")
        )
        controllers = selectable_row.observe_controllers()
        row_click = next(
            controllers.get_item(index)
            for index in range(controllers.get_n_items())
            if isinstance(controllers.get_item(index), Gtk.GestureClick)
        )
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            visible, bounds = display_control.compute_bounds(selectable_row)
            self.assertTrue(visible)
            row_click.emit(
                "released",
                1,
                bounds.get_x() + bounds.get_width() / 2,
                bounds.get_y() + bounds.get_height() / 2,
            )
            self.assertTrue(selectable_check.get_active())
        finally:
            window.destroy()

        unavailable_check = next(
            widget for widget in descendants(unavailable_row)
            if isinstance(widget, Gtk.CheckButton)
        )
        self.assertFalse(unavailable_check.get_sensitive())
        self.assertFalse(any(
            isinstance(unavailable_row.observe_controllers().get_item(index), Gtk.GestureClick)
            for index in range(unavailable_row.observe_controllers().get_n_items())
        ))

    def test_active_amount_hover_uses_neutral_text_emphasis_only(self):
        """Active amount rows become stronger without receiving an accent-blue treatment."""
        active_hover_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable):hover .value-label,\n"
            ".amount-row:not(.amount-row-unavailable):hover .bold-value"
        )
        self.assertIn("color: @theme_fg_color", active_hover_rule)
        self.assertNotIn("@theme_selected_bg_color", active_hover_rule)
        self.assertIn(
            ".amount-row:not(.amount-row-unavailable):hover checkbutton",
            CSS_STYLE,
        )
        self.assertNotIn(
            ".amount-row-unavailable:hover .value-label",
            CSS_STYLE,
        )

    def test_active_amount_hover_lifts_muted_content_without_touching_unavailable_rows(self):
        """Active rows need a visible neutral opacity lift with no unavailable-row override."""
        normal_label_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable) .value-label"
        )
        normal_value_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable) .bold-value"
        )
        hover_text_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable):hover .value-label,\n"
            ".amount-row:not(.amount-row-unavailable):hover .bold-value"
        )
        normal_checkbox_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable) checkbutton"
        )
        hover_checkbox_rule = css_rule(
            ".amount-row:not(.amount-row-unavailable):hover checkbutton"
        )

        self.assertIn("opacity: 0.82", normal_label_rule)
        self.assertIn("opacity: 0.92", normal_value_rule)
        self.assertIn("opacity: 1", hover_text_rule)
        self.assertIn("opacity: 0.82", normal_checkbox_rule)
        self.assertIn("opacity: 1", hover_checkbox_rule)
        self.assertNotIn(".amount-row-unavailable:hover .value-label", CSS_STYLE)
        self.assertNotIn(".amount-row-unavailable:hover .bold-value", CSS_STYLE)
        self.assertNotIn(".amount-row-unavailable:hover checkbutton", CSS_STYLE)

    def test_amount_hover_and_focus_are_color_only_without_layout_shift(self):
        """Hover/focus must not change amount text or copy-control metrics."""
        metric_properties = (
            "font-weight",
            "font-size",
            "letter-spacing",
            "padding",
            "margin",
            "min-width",
            "min-height",
            "border-width",
        )
        interaction_rules = (
            css_rule(
                ".amount-row:not(.amount-row-unavailable):hover .value-label,\n"
                ".amount-row:not(.amount-row-unavailable):hover .bold-value"
            ),
            css_rule(
                "button.amount-copy-control:hover,\n"
                "button.amount-copy-control:focus-visible"
            ),
            css_rule(
                "button.amount-copy-control:hover .amount-copy-icon,\n"
                "button.amount-copy-control:focus-visible .amount-copy-icon"
            ),
        )
        for rule in interaction_rules:
            for property_name in metric_properties:
                with self.subTest(rule=rule, property_name=property_name):
                    self.assertNotIn(property_name, rule)

        row = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("amount-row")
            and "Інший рахунок:" in {label.get_text() for label in labels(widget)}
        )
        title = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.Label)
            and widget.get_text() == "Інший рахунок:"
        )
        copy = next(
            widget for widget in descendants(row)
            if isinstance(widget, Gtk.Button)
            and widget.has_css_class("amount-copy-control")
        )
        value = next(
            widget for widget in labels(copy)
            if widget.get_text() == "5.00 грн"
        )
        icon = next(
            widget for widget in descendants(copy)
            if isinstance(widget, Gtk.Image)
        )

        install_application_styles(Gtk.Widget.get_display(self.dashboard.widget))
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_size_request(824, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            normal_bounds = {
                widget: (widget.get_width(), widget.get_height())
                for widget in (title, value, copy, icon)
            }
            row.set_state_flags(Gtk.StateFlags.PRELIGHT, False)
            copy.set_state_flags(Gtk.StateFlags.FOCUSED, False)
            while GLib.MainContext.default().iteration(False):
                pass
            self.dashboard.widget.allocate(824, 700, -1, None)
            for widget, normal_size in normal_bounds.items():
                with self.subTest(widget=widget):
                    self.assertEqual(
                        normal_size,
                        (widget.get_width(), widget.get_height()),
                    )
        finally:
            row.unset_state_flags(Gtk.StateFlags.PRELIGHT)
            copy.unset_state_flags(Gtk.StateFlags.FOCUSED)
            window.destroy()

    def test_calculation_block_has_a_small_section_break_and_compact_rows(self):
        """Reference data separates from calculations without expanding the card rhythm."""
        card = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("dashboard-card")
        )
        calculations = next(
            widget for widget in children(card)
            if widget.has_css_class("dashboard-calculations-section")
        )
        self.assertGreaterEqual(calculations.get_margin_top(), 2)
        self.assertLessEqual(calculations.get_margin_top(), 6)
        self.assertGreaterEqual(calculations.get_spacing(), 4)
        self.assertLessEqual(calculations.get_spacing(), 6)

    def test_status_badges_receive_only_a_small_padding_lift(self):
        """Badge emphasis stays compact rather than turning into a new visual hierarchy."""
        for tone in ("unpaid", "paid", "prepaid", "warning", "neutral"):
            with self.subTest(tone=tone):
                rule = css_rule(f".status-badge-{tone}")
                self.assertIn("padding: 5px 14px", rule)
                self.assertIn("font-weight: bold", rule)
                self.assertNotIn("font-size: 12px", rule)

    def test_card_uses_distinct_information_calculation_and_action_sections(self):
        """A card must keep its visual rhythm through semantic child sections."""
        card = next(
            widget for widget in descendants(self.dashboard.widget)
            if widget.has_css_class("dashboard-card")
        )
        direct_children = list(children(card))
        reference = next(
            child for child in direct_children
            if isinstance(child, Gtk.Box)
            and {"Показник: 123", "Особовий рахунок: ABC"}.issubset(
                {label.get_text() for label in labels(child)}
            )
        )
        calculations = next(
            child for child in direct_children
            if isinstance(child, Gtk.Box)
            and any(
                widget.has_css_class("amount-row")
                for widget in descendants(child)
            )
        )
        actions = next(
            child for child in direct_children
            if isinstance(child, (Gtk.Box, Gtk.FlowBox))
            and buttons(child, ActionKey.BILLED.value)
        )

        self.assertGreaterEqual(reference.get_spacing(), 6)
        self.assertGreaterEqual(calculations.get_spacing(), 4)
        self.assertLessEqual(calculations.get_spacing(), 6)
        self.assertEqual(0, actions.get_margin_top())
        self.assertEqual(16, card.get_spacing())

    def test_same_cards_reflow_across_measured_threshold_in_both_directions(self):
        from tests.gtk_form_style_conformance import settle

        screen = maximal_dashboard_screen()
        self.workflow.screen = replace(screen, cards=(screen.cards[0],) * 3)
        self.dashboard.refresh()
        area = next(node for node in descendants(self.dashboard.widget)
                    if node.has_css_class("dashboard-cards"))
        cards = list(children(area))
        values = [label.get_text() for label in labels(area)]
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_default_size(900, 900)
        window.present()
        self.addCleanup(window.destroy)
        settle()
        minimum = max(card.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for card in cards)
        threshold = 2 * minimum + 24
        for direction in (Gtk.TextDirection.LTR, Gtk.TextDirection.RTL):
            area.set_direction(direction)
            for width in (threshold - 1, threshold, threshold - 1, 402, 712):
                with self.subTest(direction=direction, width=width):
                    height = area.measure(Gtk.Orientation.VERTICAL, width)[1]
                    area.allocate(width, height, -1, None)
                    self.assertEqual(cards, list(children(area)))
                    self.assertEqual(values, [label.get_text() for label in labels(area)])
                    rects = [card.compute_bounds(area)[1] for card in cards]
                    columns = 2 if width >= threshold else 1
                    expected_width = (width - 24) // 2 if columns == 2 else width
                    for rect in rects:
                        self.assertEqual(expected_width, rect.get_width())
                        self.assertGreaterEqual(rect.get_x(), 0)
                        self.assertLessEqual(rect.get_x() + rect.get_width(), width)
                    if columns == 1:
                        for first, second in zip(rects, rects[1:]):
                            self.assertEqual(24, second.get_y() - first.get_y() - first.get_height())
                    else:
                        self.assertEqual(rects[0].get_y(), rects[1].get_y())
                        self.assertEqual(24, abs(rects[0].get_x() - rects[1].get_x()) - expected_width)
                        self.assertLessEqual(abs(rects[2].get_x() - (width - expected_width) / 2), 1)
                        self.assertEqual(24, rects[2].get_y() - rects[0].get_y() - rects[0].get_height())
                    for card in cards:
                        for control in descendants(card):
                            if isinstance(control, (Gtk.Button, Gtk.CheckButton)) and control.should_layout():
                                ok, rect = control.compute_bounds(card)
                                self.assertTrue(ok)
                                self.assertGreaterEqual(rect.get_x(), 0)
                                self.assertLessEqual(rect.get_x() + rect.get_width(), card.get_width())
        copy = next(button for button in buttons(area) if button.has_css_class("amount-copy-control"))
        copy.grab_focus()
        self.assertTrue(copy.activate())
        settle()
        settle()
        self.assertEqual("copy", self.callbacks.calls[-1][0])
        self.assertEqual(Decimal("12.50"), self.callbacks.calls[-1][1])
        self.assertEqual((Decimal("12.50"), screen.context), self.callbacks.retained)
        check = next(node for node in descendants(area)
                     if isinstance(node, Gtk.CheckButton) and node.get_sensitive())
        check.set_active(True)
        self.assertTrue(self.dashboard._selected_amounts)

    def test_desktop_shell_allocates_dashboard_actions_inside_main_pane(self):
        """Dashboard actions remain visible at 824px and 1000px desktop client widths."""
        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                page = self.dashboard.widget
                parent = page.get_parent()
                if parent is not None:
                    parent.remove(page)
                shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
                sidebar = Gtk.Box()
                sidebar.set_size_request(200, -1)
                shell.append(sidebar)
                main = Gtk.Box()
                main.set_hexpand(True)
                shell.append(main)
                window = Gtk.Window()
                window.set_child(shell)
                main.append(page)
                window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
                window.present()
                from gi.repository import GLib
                while GLib.MainContext.default().iteration(False):
                    pass
                shell.allocate(shell_width, 700, -1, None)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.dashboard.widget.get_policy()[0])
                for button in buttons(self.dashboard.widget, ActionKey.BILLED.value):
                    visible, bounds = button.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())
                window.destroy()

    def test_desktop_dashboard_cards_fill_equal_columns_with_a_compact_gap(self):
        """At desktop widths, paired cards fill equal columns and the odd card stays centered."""
        screen = maximal_dashboard_screen()
        self.workflow.screen = replace(
            screen,
            cards=(screen.cards[0], screen.cards[0], screen.cards[0]),
        )
        self.dashboard.refresh()
        page = self.dashboard.widget
        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar = Gtk.Box()
        sidebar.set_size_request(200, -1)
        shell.append(sidebar)
        main = Gtk.Box()
        main.set_hexpand(True)
        main.append(page)
        shell.append(main)
        window = Gtk.Window()
        window.set_child(shell)

        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
                window.present()
                from gi.repository import GLib
                while GLib.MainContext.default().iteration(False):
                    pass
                shell.allocate(shell_width, 700, -1, None)
                grid = next(
                    widget for widget in descendants(page)
                    if widget.has_css_class("dashboard-cards")
                )
                cards = [
                    widget for widget in descendants(grid)
                    if widget.has_css_class("dashboard-card")
                ]
                first_bounds = cards[0].compute_bounds(grid)[1]
                second_bounds = cards[1].compute_bounds(grid)[1]
                odd_card = cards[-1]
                odd_bounds = odd_card.compute_bounds(grid)[1]
                self.assertEqual(first_bounds.get_width(), second_bounds.get_width())
                self.assertEqual(first_bounds.get_width(), odd_bounds.get_width())
                gap = second_bounds.get_x() - (first_bounds.get_x() + first_bounds.get_width())
                self.assertGreaterEqual(gap, 8)
                self.assertLessEqual(gap, 24)
                self.assertLessEqual(
                    abs(
                        odd_bounds.get_x()
                        - (grid.get_width() - odd_bounds.get_width()) / 2
                    ),
                    1,
                )
        window.destroy()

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
