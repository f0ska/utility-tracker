# pyright: reportMissingImports=false

import unittest
from dataclasses import replace
from decimal import Decimal
from itertools import count
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from application.desktop.contract import (
    ActionKey,
    ActionTone,
    DashboardAccountSummary,
    DashboardAction,
    DashboardAmount,
    DashboardCard,
    DashboardGroup,
    DashboardScreen,
    DesktopActionCommand,
)
from core.households import HouseholdContext
from gtk_ui.dashboard import GtkDashboard
from gtk_ui.form_style import Adw
from gtk_ui.styles import install_application_styles
from tests.parity.dashboard_cases import (
    EXPECTED_DASHBOARD_ACTION_CALLS,
    RecordingDashboardCallbacks,
    StubDashboardWorkflow,
    empty_dashboard_screen,
    maximal_dashboard_screen,
    status_tone_dashboard_screen,
)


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


class GtkRecordingDashboardCallbacks:
    def __init__(self) -> None:
        self._recorder = RecordingDashboardCallbacks()
        self.retained_actions: list[DesktopActionCommand] = []

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None:
        self.retained_actions.append(command)

    def open_provider_followup(self, context, notice, *, switch):
        self.calls.append(("provider-followup", context, notice, switch))

    @property
    def calls(self) -> list[tuple[object, ...]]:
        return self._recorder.calls

    @property
    def retained(self) -> tuple[object, object]:
        return self._recorder.retained

    def perform_dashboard_action(
        self, key: ActionKey, period: str, service_key: str,
    ) -> None:
        self._recorder.perform_dashboard_action(key, period, service_key)

    def open_retained_dashboard_details(
        self, period: str, context: HouseholdContext | None,
    ) -> None:
        self._recorder.open_retained_dashboard_details(period, context)

    def open_retained_quick_report(
        self, period: str, context: HouseholdContext | None,
    ) -> None:
        self._recorder.open_retained_quick_report(period, context)

    def copy_retained_amount(
        self, amount: Decimal, context: HouseholdContext | None,
    ) -> bool:
        self._recorder.copy_retained_amount(amount, context)
        return True


class GtkDashboardConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()
        install_application_styles(Gtk.Window().get_display())

    def setUp(self):
        self.workflow = StubDashboardWorkflow(maximal_dashboard_screen())
        self.callbacks = GtkRecordingDashboardCallbacks()
        self.dashboard = GtkDashboard(self.workflow, self.callbacks)
        self.dashboard.refresh()

    def test_real_household_fixed_credit_card(self):
        from application.desktop.contract import SubmitHouseholdFinancial
        from composition import build_desktop_workflow
        from core.catalog import TariffRateDefinition
        from core.period_workflow import UtilityPeriodInput
        from tests.test_household_desktop import HouseholdDesktopTests
        from tests.test_household_periods import reporting_day

        fixture = HouseholdDesktopTests('test_household_dashboard_ordinary_saved_charge')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        household = fixture.store.create_household('Waste').household_id
        account = fixture.store.create_account(household, 'Waste account')
        plan = fixture.store.create_plan('garbage', 'Waste rate', rates={'monthly': (TariffRateDefinition('2026-01-01', Decimal('47.06')),)})
        service = fixture.store.create_service(household, 'garbage', 'Waste', '2026-02', account.account_id, plan.plan_id)
        with fixture.reporting_clock('2026-02'):
            fixture.periods.save(fixture.periods.editor(household, '2026-02'), (UtilityPeriodInput(service.service_id),))
        workflow = build_desktop_workflow(fixture.store.connection_factory, clock=lambda: reporting_day('2026-02'))
        workflow.select_household(household)
        form = workflow.financial_form('2026-01', account_id=account.account_id)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal('377.42'), reason='Opening credit'))
        self.workflow.screen = workflow.dashboard()
        self.dashboard.refresh()
        nodes = list(descendants(self.dashboard.widget))
        text = {label.get_text() for label in labels(self.dashboard.widget)}
        self.assertTrue({'Фіксований тариф', 'Переплата рахунку: 330.36 грн', '47.06 грн', 'Рахунок покрито переплатою'}.issubset(text))
        self.assertFalse(any(t.startswith('Особовий рахунок:') for t in text))
        self.assertTrue(any(w.has_css_class('dashboard-card') for w in nodes))
        self.assertTrue(any(w.has_css_class('status-badge-paid') for w in nodes))
        self.assertTrue(any(w.has_css_class('amount-copy-control') for w in nodes))
        from tests.gtk_form_style_conformance import settle
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.present()
        self.addCleanup(window.destroy)
        settle()
        area = next(w for w in descendants(self.dashboard.widget) if w.has_css_class('dashboard-cards'))
        card = next(w for w in descendants(area) if w.has_css_class('dashboard-card'))
        for width in (402, 712):
            with self.subTest(width=width):
                height = area.measure(Gtk.Orientation.VERTICAL, width)[1]
                area.allocate(width, height, -1, None)
                for label in labels(card):
                    if label.get_text() in {'Фіксований тариф', 'Переплата рахунку: 330.36 грн', '47.06 грн', 'Рахунок покрито переплатою'}:
                        visible, bounds = label.compute_bounds(card)
                        self.assertTrue(visible)
                        self.assertGreater(bounds.get_width(), 0)
                        self.assertGreater(bounds.get_height(), 0)
                        self.assertGreaterEqual(bounds.get_x(), 0)
                        self.assertLessEqual(bounds.get_x() + bounds.get_width(), card.get_width() + 1)

    def test_real_household_reading_card_omits_due(self):
        from tests.test_household_desktop import HouseholdDesktopTests

        fixture = HouseholdDesktopTests('test_household_dashboard_ordinary_saved_charge')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.install(fixture.a, 'a')
        fixture.save(fixture.a, '2026-01', '110')
        workflow = fixture.build()
        workflow.select_household(fixture.a)
        self.workflow.screen = workflow.dashboard()
        self.dashboard.refresh()
        text = {label.get_text() for label in labels(self.dashboard.widget)}
        self.assertIn('Показник: 110', text)
        self.assertFalse(any(t.startswith(('До оплати:', 'Борг рахунку:')) for t in text))
        self.assertTrue(any(w.has_css_class('amount-copy-control') for w in descendants(self.dashboard.widget)))
        self.assertTrue(any(isinstance(w, Gtk.CheckButton) for w in descendants(self.dashboard.widget)))

    def test_copy_feedback_lifecycle_and_outcomes(self):
        controls = [b for b in buttons(self.dashboard.widget)
                    if b.has_css_class("amount-copy-control")]
        pending = {}
        removed = []
        source_ids = count(1)

        def schedule(delay, callback):
            self.assertEqual(delay, 1500)
            source = next(source_ids)
            pending[source] = callback
            return source

        def cancel(source):
            removed.append(source)
            pending.pop(source)

        first, second = controls[:2]
        icon = next(w for w in descendants(first) if isinstance(w, Gtk.Image))
        checks = [w for w in descendants(self.dashboard.widget) if isinstance(w, Gtk.CheckButton)]
        initial_checks = [w.get_active() for w in checks]
        with patch("gtk_ui.dashboard.GLib.timeout_add", side_effect=schedule), patch(
            "gtk_ui.dashboard.GLib.source_remove", side_effect=cancel
        ), patch.object(first, "update_property", wraps=first.update_property) as accessible:
            first.emit("clicked")
            self.assertTrue(first.has_css_class("amount-copied"))
            self.assertEqual(icon.get_icon_name(), "object-select-symbolic")
            self.assertEqual(first.get_tooltip_text(), "Скопійовано")
            self.assertEqual(accessible.call_args.args[1],
                             ["Скопійовано: 12.50 грн. Копіювати знову"])
            first.emit("clicked")
            self.assertEqual(len(pending), 1)
            self.assertEqual(len(removed), 1)
            second.emit("clicked")
            self.assertEqual(len(pending), 2)
            source = self.dashboard._copy_feedback[first][0]
            self.assertEqual(pending.pop(source)(), GLib.SOURCE_REMOVE)
            self.assertFalse(first.has_css_class("amount-copied"))
            self.assertEqual(icon.get_icon_name(), "edit-copy-symbolic")
            self.assertEqual(first.get_tooltip_text(), "Копіювати суму")
            self.assertEqual(accessible.call_args.args[1], ["Копіювати суму: 12.50 грн"])
            self.assertTrue(second.has_css_class("amount-copied"))
            for result in (False, None):
                first.emit("clicked")
                with patch.object(self.callbacks, "copy_retained_amount", return_value=result):
                    first.emit("clicked")
                self.assertFalse(first.has_css_class("amount-copied"))
                self.assertNotIn(first, self.dashboard._copy_feedback)
            first.emit("clicked")
            self.assertTrue(first.has_css_class("amount-copied"))
            self.assertEqual([w.get_active() for w in checks], initial_checks)
            self.dashboard.widget.emit("unmap")
            self.assertFalse(pending)
            self.assertFalse(second.has_css_class("amount-copied"))
            first.emit("clicked")
            self.dashboard.refresh()
            self.assertFalse(pending)
            self.assertFalse(first.has_css_class("amount-copied"))
            current = next(b for b in buttons(self.dashboard.widget)
                           if b.has_css_class("amount-copy-control"))
            with patch.object(self.callbacks, "copy_retained_amount",
                              side_effect=lambda *_: (self.dashboard.refresh(), True)[1]):
                current.emit("clicked")
            self.assertFalse(pending)
            self.assertFalse(current.has_css_class("amount-copied"))
        self.assertFalse(self.dashboard._copy_feedback)

    def test_copy_rendered_colors_and_geometry(self):
        control = next(b for b in buttons(self.dashboard.widget)
                       if b.has_css_class("amount-copy-control"))
        value = labels(control)[0]
        icon = next(w for w in descendants(control) if isinstance(w, Gtk.Image))
        row = control.get_parent()
        check = next(w for w in descendants(row) if isinstance(w, Gtk.CheckButton))
        unavailable = next(w for w in descendants(self.dashboard.widget)
                           if w.has_css_class("amount-copy-unavailable"))
        plain = labels(unavailable)[0]
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_default_size(824, 700)
        window.present()

        def state():
            while GLib.MainContext.default().iteration(False):
                pass
            self.dashboard.widget.allocate(824, 700, -1, None)
            return tuple(w.get_style_context().get_color().to_string() for w in (value, icon, plain))

        try:
            idle = state()
            self.assertEqual(idle[0], idle[1])
            self.assertEqual(1, value.get_opacity())
            self.assertEqual(1, icon.get_opacity())
            selection_idle = check.get_opacity()
            row.set_state_flags(Gtk.StateFlags.PRELIGHT, False)
            self.assertEqual(idle, state())
            self.assertEqual(selection_idle, check.get_opacity())
            row.unset_state_flags(Gtk.StateFlags.PRELIGHT)
            check.set_state_flags(Gtk.StateFlags.PRELIGHT, False)
            self.assertEqual(idle, state())
            self.assertEqual(1, check.get_opacity())
            check.unset_state_flags(Gtk.StateFlags.PRELIGHT)
            state()
            dimensions = tuple((w.get_width(), w.get_height()) for w in (row, control))
            for flag in (Gtk.StateFlags.PRELIGHT, Gtk.StateFlags.FOCUS_VISIBLE):
                control.set_state_flags(flag, False)
                active = state()
                self.assertEqual(active[0], active[1])
                self.assertEqual(selection_idle, check.get_opacity())
                self.assertEqual((1, 1), (value.get_opacity(), icon.get_opacity()))
                self.assertNotEqual(active[0], idle[0])
                self.assertEqual(active[2], idle[2])
                with patch("gtk_ui.dashboard.GLib.timeout_add", return_value=999), patch(
                    "gtk_ui.dashboard.GLib.source_remove"
                ):
                    control.emit("clicked")
                    success = state()
                    self.assertEqual(success[0], success[1])
                    self.assertNotEqual(success[0], active[0])
                    self.assertEqual(dimensions, tuple((w.get_width(), w.get_height())
                                                      for w in (row, control)))
                    self.dashboard._clear_copy_feedback()
                control.unset_state_flags(flag)
                row.unset_state_flags(Gtk.StateFlags.PRELIGHT)
                self.assertEqual(state(), idle)
                self.assertEqual(dimensions, tuple((w.get_width(), w.get_height())
                                                  for w in (row, control)))
            print("copy colors:", idle, active, success, "row/control:", dimensions)
        finally:
            window.destroy()

    def test_reading_reminder_uses_warning_palette_in_both_themes(self):
        window = Gtk.Window(child=self.dashboard.widget)
        manager = Adw.StyleManager.get_for_display(window.get_display())
        original = manager.get_color_scheme()
        install_application_styles(window.get_display())
        try:
            window.present()
            for scheme, warning, info in (
                (Adw.ColorScheme.FORCE_LIGHT, 'rgb(137,101,47)', 'rgb(65,103,125)'),
                (Adw.ColorScheme.FORCE_DARK, 'rgb(233,204,150)', 'rgb(175,212,229)'),
            ):
                manager.set_color_scheme(scheme)
                for css_class, expected in (('reminder-banner', warning), ('reminder-banner-info', info)):
                    reminders = [w for w in descendants(window) if w.has_css_class(css_class)]
                    self.assertTrue(reminders)
                    for banner in reminders:
                        self.assertEqual(expected, banner.get_style_context().get_color().to_string())
        finally:
            window.destroy()
            manager.set_color_scheme(original)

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
        self.assertEqual(1, sum(
            widget.has_css_class("reminder-banner")
            for widget in widgets
        ))
        self.assertEqual(1, sum(
            widget.has_css_class("reminder-banner-info")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("status-badge-unpaid")
            for widget in widgets
        ))
        self.assertTrue(buttons(self.dashboard.widget, ActionKey.PAY.value)[0].has_css_class("btn-primary"))
        menu = next(widget for widget in widgets if isinstance(widget, Gtk.MenuButton))
        self.assertEqual("Дії картки", menu.get_tooltip_text())
        self.assertEqual("⋯", menu.get_child().get_text())
        for key in (ActionKey.SKIP, ActionKey.CANCEL_SKIP, ActionKey.CANCEL_PAYMENT):
            button = buttons(self.dashboard.widget, key.value)[0]
            self.assertIsNotNone(button.get_ancestor(Gtk.Popover))
        billed = buttons(self.dashboard.widget, ActionKey.BILLED.value)[0]
        self.assertTrue(billed.has_css_class("btn-secondary"))
        self.assertIsNone(billed.get_ancestor(Gtk.Popover))
        self.assertIsNone(buttons(self.dashboard.widget, ActionKey.PAY.value)[0].get_ancestor(Gtk.Popover))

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

    def test_native_selection_and_copy_have_separate_targets(self):
        row = next(w for w in descendants(self.dashboard.widget)
                   if w.has_css_class("amount-row") and "Інший рахунок:" in
                   {label.get_text() for label in labels(w)})
        check = next(w for w in descendants(row) if isinstance(w, Gtk.CheckButton))
        copy = next(w for w in descendants(row) if isinstance(w, Gtk.Button))
        title = check.get_child()
        self.assertEqual("Інший рахунок:", title.get_text())
        self.assertTrue(check.has_css_class("amount-selection-control"))
        controllers = row.observe_controllers()
        self.assertFalse(any(isinstance(controllers.get_item(i), Gtk.GestureClick)
                             for i in range(controllers.get_n_items())))
        changes = []
        check.connect("toggled", lambda button: changes.append(button.get_active()))
        window = Gtk.Window()
        window.set_child(self.dashboard.widget)
        window.set_default_size(824, 700)
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        self.dashboard.widget.allocate(824, 700, -1, None)
        try:
            value = labels(copy)[0]
            icon = next(w for w in descendants(copy) if isinstance(w, Gtk.Image))
            bounds_by_zone = []
            for child, owner in ((title, check), (value, copy), (icon, copy)):
                ok, bounds = child.compute_bounds(row)
                self.assertTrue(ok)
                self.assertGreater(bounds.get_width(), 0)
                self.assertGreater(bounds.get_height(), 0)
                target = row.pick(bounds.get_x() + bounds.get_width() / 2,
                                  bounds.get_y() + bounds.get_height() / 2,
                                  Gtk.PickFlags.DEFAULT)
                self.assertTrue(target is owner or target.is_ancestor(owner))
                bounds_by_zone.append(bounds)
            self.assertLessEqual(bounds_by_zone[0].get_x() + bounds_by_zone[0].get_width(),
                                 bounds_by_zone[1].get_x())
            self.assertLessEqual(bounds_by_zone[2].get_x() + bounds_by_zone[2].get_width(),
                                 row.get_width())
            self.assertTrue(check.activate())
            self.assertEqual([True], changes)
            copy.emit("clicked")
            self.assertEqual([True], changes)
            self.assertEqual([("copy", Decimal("5.00"))], self.callbacks.calls)
        finally:
            window.destroy()

    def test_native_checkbox_activation_toggles_exactly_once(self):
        check = next(w for w in descendants(self.dashboard.widget)
                     if isinstance(w, Gtk.CheckButton) and w.get_sensitive())
        changes = []
        check.connect("toggled", lambda button: changes.append(button.get_active()))
        self.assertTrue(check.activate())
        self.assertEqual([True], changes)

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

    def test_selectable_noncopyable_amount_is_passive(self):
        row = next(w for w in descendants(self.dashboard.widget)
                   if w.has_css_class("amount-row") and "Розраховано:" in
                   {label.get_text() for label in labels(w)})
        check = next(w for w in descendants(row) if isinstance(w, Gtk.CheckButton))
        display = next(w for w in descendants(row)
                       if w.has_css_class("amount-copy-unavailable"))
        self.assertNotIsInstance(display, Gtk.Button)
        self.assertFalse(check.get_active())
        self.assertEqual(0, display.observe_controllers().get_n_items())
        self.assertTrue(check.activate())
        self.assertTrue(check.get_active())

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
        self.assertFalse(selectable_check.get_active())
        self.assertTrue(selectable_check.activate())
        self.assertTrue(selectable_check.get_active())

        unavailable_check = next(
            widget for widget in descendants(unavailable_row)
            if isinstance(widget, Gtk.CheckButton)
        )
        self.assertFalse(unavailable_check.get_sensitive())
        self.assertFalse(any(
            isinstance(unavailable_row.observe_controllers().get_item(index), Gtk.GestureClick)
            for index in range(unavailable_row.observe_controllers().get_n_items())
        ))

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

    def test_status_badges_render_their_semantic_foregrounds(self):
        self.workflow.screen = status_tone_dashboard_screen()
        self.dashboard.refresh()
        window = Gtk.Window(child=self.dashboard.widget)
        manager = Adw.StyleManager.get_for_display(window.get_display())
        original = manager.get_color_scheme()
        install_application_styles(window.get_display())
        try:
            window.present()
            badges = tuple(w for w in labels(window)
                           if any(role.startswith('status-badge-') for role in w.get_css_classes()))
            for scheme, danger, success, warning, neutral in (
                (Adw.ColorScheme.FORCE_LIGHT, '148,63,70', '56,99,77', '137,101,47', '75,85,99'),
                (Adw.ColorScheme.FORCE_DARK, '240,180,184', '167,215,187', '233,204,150', '207,214,223'),
            ):
                manager.set_color_scheme(scheme)
                for tone, color in (('unpaid', danger), ('paid', success), ('prepaid', warning),
                                    ('warning', warning), ('neutral', neutral)):
                    badge = next(w for w in badges if w.has_css_class(f'status-badge-{tone}'))
                    self.assertEqual(f'rgb({color})', badge.get_style_context().get_color().to_string())
        finally:
            window.destroy()
            manager.set_color_scheme(original)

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
                            if isinstance(control, (Gtk.Button, Gtk.CheckButton, Gtk.MenuButton)) and control.get_mapped():
                                ok, rect = control.compute_bounds(card)
                                self.assertTrue(ok)
                                self.assertGreaterEqual(rect.get_x(), 0)
                                self.assertLessEqual(rect.get_x() + rect.get_width(), card.get_width())
        copy = next(button for button in buttons(area) if button.has_css_class("amount-copy-control"))
        copy.grab_focus()
        self.assertTrue(copy.activate())
        settle()
        settle()
        self.assertTrue(copy.has_css_class("amount-copied"))
        self.assertEqual(copy.get_tooltip_text(), "Скопійовано")
        check_states = [node.get_active() for node in descendants(area)
                        if isinstance(node, Gtk.CheckButton)]
        self.assertFalse(any(check_states))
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
                menus = [widget for widget in descendants(self.dashboard.widget)
                         if isinstance(widget, Gtk.MenuButton)]
                self.assertTrue(menus)
                for button in menus:
                    self.assertTrue(button.get_mapped())
                    visible, bounds = button.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())
                menu = menus[0]
                menu.popup()
                while GLib.MainContext.default().iteration(False):
                    pass
                surface = menu.get_popover().get_surface()
                east_anchors = (Gdk.Gravity.NORTH_EAST, Gdk.Gravity.SOUTH_EAST)
                self.assertIn(surface.get_rect_anchor(), east_anchors)
                self.assertIn(surface.get_surface_anchor(), east_anchors)
                menu.popdown()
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

    def test_metadata_does_not_change_flat_realized_dashboard(self):
        screen = maximal_dashboard_screen()
        cards = (screen.cards[0], replace(screen.cards[0], title="Second"), replace(screen.cards[0], title="Third"))
        plain = replace(screen, cards=cards, groups=(), accounts=())
        annotated = replace(plain, groups=(DashboardGroup("x", "Hidden group", tuple(reversed(cards))),),
                            accounts=(DashboardAccountSummary("a", "Hidden account", "12", "status"),))

        def snapshot(model, width):
            dashboard = GtkDashboard(StubDashboardWorkflow(model), self.callbacks)
            dashboard.refresh()
            window = Gtk.Window()
            window.set_child(dashboard.widget)
            window.set_default_size(width, 800)
            window.present()
            while GLib.MainContext.default().iteration(False):
                pass
            dashboard.widget.allocate(width, 800, -1, None)
            nodes = list(descendants(dashboard.widget))
            areas = [w for w in nodes if w.has_css_class("dashboard-cards")]
            self.assertEqual(1, len(areas))
            rendered_cards = [w for w in children(areas[0])]
            self.assertEqual(3, len(rendered_cards))
            result = ([(type(w).__name__, tuple(sorted(w.get_css_classes())),
                        w.get_text() if isinstance(w, Gtk.Label) else
                        w.get_label() if isinstance(w, Gtk.Button) else None)
                       for w in nodes],
                      [(w.compute_bounds(areas[0])[1].get_x(), w.compute_bounds(areas[0])[1].get_y(),
                        w.get_width(), w.get_height()) for w in rendered_cards])
            self.assertNotIn("Hidden group", [w.get_text() for w in nodes if isinstance(w, Gtk.Label)])
            self.assertFalse(any(w.get_label() == "Історія рахунку" for w in nodes if isinstance(w, Gtk.Button)))
            window.destroy()
            return result

        for width in (620, 1024, 1200):
            self.assertEqual(snapshot(plain, width), snapshot(annotated, width))

        self.workflow.screen = replace(annotated, empty_message="Empty")
        self.dashboard.refresh()
        nodes = list(descendants(self.dashboard.widget))
        empty = next(w for w in nodes if isinstance(w, Gtk.Label) and w.get_text() == "Empty")
        self.assertTrue(empty.get_wrap())
        self.assertEqual(1, empty.get_width_chars())
        self.assertEqual(Pango.WrapMode.WORD_CHAR, empty.get_wrap_mode())
        self.assertFalse(any(w.has_css_class("dashboard-cards") for w in nodes))

    def test_independent_agreement_amounts_and_retained_command(self):
        screen = maximal_dashboard_screen()
        context = HouseholdContext("household", "household-id", 1)
        base = screen.cards[0]
        amount = next(a for a in base.amounts if a.selectable and a.copyable)
        first = replace(base, service_key="agreement-1", amounts=(replace(amount, value=Decimal("12.50"), selection_group="agreement-1"),))
        command = DesktopActionCommand(context, ActionKey.SKIP, screen.period, "agreement-2")
        second = replace(base, service_key="agreement-2", title="Second", amounts=(replace(amount, value=Decimal("7.25"), display="7.25 грн", selection_group="agreement-2"),),
                         actions=(DashboardAction(ActionKey.SKIP, "Skip second", ActionTone.SECONDARY, command),))
        self.workflow.screen = replace(screen, cards=(first, second), context=context)
        self.dashboard.refresh()
        checks = [w for w in descendants(self.dashboard.widget) if isinstance(w, Gtk.CheckButton)]
        for check in checks:
            check.set_active(True)
        self.assertIn("19.75", self.dashboard._total_label.get_text())
        copies = [b for b in buttons(self.dashboard.widget) if b.has_css_class("amount-copy-control")]
        copies[0].emit("clicked")
        copies[1].emit("clicked")
        self.assertEqual((Decimal("7.25"), context), self.callbacks.retained)
        buttons(self.dashboard.widget, "Skip second")[0].emit("clicked")
        self.assertEqual([command], self.callbacks.retained_actions)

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
