import unittest

from application import ActionKey, RefreshTarget
from ui.dashboard_actions import apply_dashboard_action
from ui.refresh import apply_refreshes
from ui.styles import HISTORY_TONE_COLORS


class RecordingRefreshHost:
    def __init__(self, *, active_tab="dashboard", details_period=None):
        self.active_tab = active_tab
        self.details_period = details_period
        self.details_origin = "history"
        self.calls = []

    def refresh_meters(self):
        self.calls.append("meters")

    def refresh_accounts(self):
        self.calls.append("accounts")

    def refresh_dashboard(self):
        self.calls.append("dashboard")

    def refresh_history(self):
        self.calls.append("history")

    def refresh_tariffs(self):
        self.calls.append("tariffs")

    def show_details_view(self, period, origin="dashboard"):
        self.calls.append(("details", period, origin))


class RecordingDashboardActionHost:
    def __init__(self):
        self.calls = []

    def on_enter_billed_clicked(self, period, service_key):
        self.calls.append((ActionKey.BILLED, period, service_key))

    def on_pay_clicked(self, period, service_key):
        self.calls.append((ActionKey.PAY, period, service_key))

    def on_skip_clicked(self, period, service_key):
        self.calls.append((ActionKey.SKIP, period, service_key))

    def on_cancel_skip_clicked(self, period, service_key):
        self.calls.append((ActionKey.CANCEL_SKIP, period, service_key))

    def on_cancel_payment_clicked(self, period, service_key):
        self.calls.append((ActionKey.CANCEL_PAYMENT, period, service_key))


class GtkPresentationContractTests(unittest.TestCase):
    def test_history_adapter_maps_every_workflow_tone(self):
        self.assertTrue({
            "paid", "prepaid", "unpaid", "warning", "neutral",
        }.issubset(HISTORY_TONE_COLORS))

    def test_refresh_router_applies_every_requested_target_in_stable_order(self):
        host = RecordingRefreshHost(active_tab="details", details_period="2026-06")

        apply_refreshes(host, set(RefreshTarget))

        self.assertEqual([
            "meters",
            "accounts",
            "dashboard",
            "history",
            "tariffs",
            ("details", "2026-06", "history"),
        ], host.calls)

    def test_refresh_router_ignores_details_when_the_screen_is_not_open(self):
        host = RecordingRefreshHost(
            active_tab="dashboard",
            details_period="2026-06",
        )

        apply_refreshes(host, {RefreshTarget.DETAILS, RefreshTarget.DASHBOARD})

        self.assertEqual(["dashboard"], host.calls)

    def test_refresh_router_ignores_details_without_a_period(self):
        host = RecordingRefreshHost(active_tab="details")

        apply_refreshes(host, {RefreshTarget.DETAILS})

        self.assertEqual([], host.calls)

    def test_dashboard_shell_routes_every_supported_action(self):
        host = RecordingDashboardActionHost()
        supported = (
            ActionKey.BILLED,
            ActionKey.PAY,
            ActionKey.SKIP,
            ActionKey.CANCEL_SKIP,
            ActionKey.CANCEL_PAYMENT,
        )

        for key in supported:
            apply_dashboard_action(host, key, "2026-06", "gas")

        self.assertEqual([
            (key, "2026-06", "gas") for key in supported
        ], host.calls)

    def test_dashboard_shell_rejects_actions_owned_by_other_screens(self):
        host = RecordingDashboardActionHost()

        with self.assertRaisesRegex(ValueError, "Unsupported dashboard action"):
            apply_dashboard_action(
                host,
                ActionKey.DETAILS,
                "2026-06",
                "gas",
            )


if __name__ == "__main__":
    unittest.main()
