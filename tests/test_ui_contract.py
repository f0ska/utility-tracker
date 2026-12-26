"""Window state both desktops take from the shared navigation."""
import unittest
from types import SimpleNamespace
from typing import cast

from application import ActionKey, RefreshTarget
from application.desktop.contract import (
    ConflictError,
    DataTable,
    DesktopActionCommand,
    DetailsScreen,
    MutationResult,
)
from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdContext
from presentation.households.accounts import HouseholdAccountScreen
from presentation.households.selection import HouseholdSelector
from presentation.households.services import HouseholdServicesScreen
from presentation.navigation import (
    SIDEBAR_ROUTES,
    ApplicationLog,
    GuideState,
    ShellNavigation,
)

ACTIONS = {
    ActionKey.BILLED: "open_billed_form",
    ActionKey.PAY: "open_payment_form",
}


class StubWorkflows:
    def __init__(self):
        self.context: HouseholdContext | None = HouseholdContext("household", "home", 1)
        self.households: tuple[str, ...] = ("home",)
        self.executed: list[DesktopActionCommand] = []

    def list_households(self):
        return self.households

    def enter_household_management(self):
        self.context = None

    def validate_context(self, context):
        if context != self.context:
            raise ConflictError("stale")

    def details(self, period):
        return DetailsScreen(period=period, title=period, summary=DataTable((), ()), settlements=DataTable((), ()), utilities=(), back_label="")

    def dashboard(self):
        return SimpleNamespace(has_saved_charge=True)

    def execute_action(self, command):
        self.executed.append(command)
        return MutationResult("", frozenset({RefreshTarget.HISTORY}))

    def getting_started(self, _screen):
        return None


class RecordingShell(ShellNavigation):
    """Records every hook a desktop has to render."""

    application_log = cast(ApplicationLog, SimpleNamespace(
        get_log_status=lambda: {"unseen_count": 0, "error_count": 0, "last_message": None},
    ))

    def __init__(self):
        self.stub = StubWorkflows()
        self.workflows = cast(DesktopWorkflows, self.stub)
        self.calls = []
        self._initialize_shell_navigation()
        for name in (
            "show_page", "apply_sidebar_state", "refresh_page",
            "show_dashboard_prompt", "show_dashboard", "show_dashboard_guide",
            "show_guide", "show_catalogue_category", "show_details", "_open_household_creation",
            "show_readings_entry_dialog", "show_log_banner", "show_acknowledgement", *ACTIONS.values(),
        ):
            setattr(self, name, self._recorder(name))
        self.services = cast(HouseholdServicesScreen, SimpleNamespace(forget=self._recorder("forget_services")))
        self.accounts = cast(HouseholdAccountScreen, SimpleNamespace(forget=self._recorder("forget_accounts")))
        self.household_selector = cast(HouseholdSelector, SimpleNamespace(refresh=self._recorder("household_selector")))
        self._start_shell_navigation()
        self.calls.clear()

    def _recorder(self, name):
        return lambda *args, **kwargs: self.calls.append((name, *args, *kwargs.values()))

    def named(self, *names):
        return [call for call in self.calls if call[0] in names]


class ShellNavigationTests(unittest.TestCase):
    def setUp(self):
        self.shell = RecordingShell()

    def enabled(self):
        return [entry.route for entry in SIDEBAR_ROUTES if self.shell.route_enabled(entry.route)]

    def test_refreshes_apply_once_in_a_stable_order(self):
        self.shell.show_details_view("2026-06", "history")
        self.shell.calls.clear()

        self.shell._apply_refreshes(set(RefreshTarget))

        self.assertEqual(
            [
                ("refresh_page", "meters"), ("refresh_page", "service-account"),
                ("refresh_page", "services"), ("show_dashboard",), ("refresh_page", "history"),
                ("refresh_page", "catalogue"), ("show_details",),
            ],
            [call[:2] if call[0] == "refresh_page" else call[:1]
             for call in self.shell.named("refresh_page", "show_dashboard", "show_details")],
        )

    def test_closed_details_are_not_refreshed(self):
        self.shell.show_details_view("2026-06")
        self.shell.close_details()
        self.shell.calls.clear()

        self.shell._apply_refreshes({RefreshTarget.DETAILS})

        self.assertEqual([], self.shell.calls)

    def test_dashboard_actions_reach_their_form_or_command(self):
        def command(key):
            context = self.shell.stub.context
            assert context is not None
            return DesktopActionCommand(context, key, "2026-06", "gas")

        for key, hook in ACTIONS.items():
            with self.subTest(action=key):
                self.shell.calls.clear()
                self.shell.perform_retained_dashboard_action(command(key))
                self.assertEqual([(hook, "2026-06", "gas")], self.shell.calls)
        for key in (ActionKey.SKIP, ActionKey.CANCEL_SKIP):
            with self.subTest(action=key):
                self.shell.calls.clear()
                self.shell.perform_retained_dashboard_action(command(key))
                self.assertEqual(command(key), self.shell.stub.executed[-1])
                self.assertEqual([("refresh_page", "history")], self.shell.calls)
        with self.assertRaisesRegex(ValueError, "Unsupported dashboard action"):
            self.shell.perform_retained_dashboard_action(command(ActionKey.DETAILS))

    def test_routes_follow_household_selection_and_management(self):
        self.assertEqual([entry.route for entry in SIDEBAR_ROUTES], self.enabled())

        self.shell.switch_tab("household-management")
        self.assertEqual(["catalogue", "settings", "getting-started"], self.enabled())
        self.assertFalse(self.shell.readings_enabled)
        self.shell.calls.clear()
        self.shell.switch_tab("history")
        self.assertEqual("household-management", self.shell.active_tab)
        self.assertEqual([], self.shell.calls)

        self.shell.stub.context = HouseholdContext("household", "home", 2)
        self.shell._workspace_changed()
        self.assertEqual("dashboard", self.shell.active_tab)
        self.assertEqual([entry.route for entry in SIDEBAR_ROUTES], self.enabled())

    def test_without_households_only_neutral_routes_are_available(self):
        self.shell.stub.households = ()
        self.shell.stub.context = None
        self.shell._workspace_changed()

        self.assertEqual(["dashboard", "catalogue", "settings", "getting-started"], self.enabled())
        guide = self.shell.named("show_dashboard_guide")[-1][1]
        self.assertFalse(guide.has_active_households)

    def test_details_return_to_the_page_they_were_opened_from(self):
        self.shell.show_details_view("2026-06", "history")
        self.assertEqual("details", self.shell.active_tab)
        self.assertEqual("history", self.shell.active_sidebar_route)
        self.assertEqual("Історія", self.shell.named("show_details")[-1][2])

        self.shell.calls.clear()
        self.shell.close_details()

        self.assertEqual("history", self.shell.active_tab)
        self.assertEqual([("refresh_page", "history", False)], self.shell.named("refresh_page"))

    def test_commands_of_a_replaced_workspace_are_refused(self):
        stale = HouseholdContext("household", "other", 0)
        self.shell.open_retained_history_details("2026-06", stale)
        self.shell._navigate_guide(GuideState(stale, None, True), "period")

        self.assertEqual("dashboard", self.shell.active_tab)
        self.assertEqual(
            [("show_acknowledgement", "Помилка", "❌ stale", "danger", None)] * 2,
            self.shell.named("show_acknowledgement", "show_readings_entry_dialog"),
        )


if __name__ == "__main__":
    unittest.main()
