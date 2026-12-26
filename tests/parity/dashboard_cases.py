from dataclasses import replace
from decimal import Decimal

from application.desktop.contract import (
    ActionKey,
    ActionTone,
    DashboardAction,
    DashboardAmount,
    DashboardCard,
    DashboardReminder,
    DashboardScreen,
    DesktopActionCommand,
    ReminderTone,
    StatusTone,
)
from core.households import HouseholdContext

DASHBOARD_CONTEXT = HouseholdContext("household", "dashboard", 1)


class StubDashboardWorkflow:
    def __init__(self, screen: DashboardScreen):
        self.screen = screen

    def dashboard(self) -> DashboardScreen:
        return self.screen


class RecordingDashboardCallbacks:
    def __init__(self):
        self.calls: list[tuple[object, ...]] = []

    def open_retained_dashboard_details(self, period, context):
        self.retained = (period, context)
        self.open_dashboard_details(period)

    def open_retained_quick_report(self, period, context):
        self.retained = (period, context)
        self.open_quick_report(period)

    def copy_retained_amount(self, amount, context):
        self.retained = (amount, context)
        self.copy_amount(amount)
        return True

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None:
        self.calls.append(("action", command))

    def open_dashboard_details(self, period: str) -> None:
        self.calls.append(("details", period))

    def open_quick_report(self, period: str) -> None:
        self.calls.append(("report", period))

    def open_provider_followup(self, context, notice, *, switch: bool) -> None:
        self.calls.append(("switch" if switch else "cease", notice))

    def copy_amount(self, amount: Decimal) -> None:
        self.calls.append(("copy", amount))


def maximal_dashboard_screen() -> DashboardScreen:
    amounts = (
        DashboardAmount(
            "calculated",
            "Розраховано",
            Decimal("10.00"),
            "10.00 грн",
            True,
            False,
            "gas",
        ),
        DashboardAmount(
            "billed",
            "Нараховано",
            Decimal("12.50"),
            "12.50 грн",
            False,
            True,
            "gas",
        ),
        DashboardAmount(
            "other",
            "Інший рахунок",
            Decimal("5.00"),
            "5.00 грн",
            True,
            True,
            "water",
        ),
        DashboardAmount(
            "replacement",
            "Уточнено",
            Decimal("7.25"),
            "7.25 грн",
            True,
            True,
            "gas",
        ),
    )
    actions = tuple(
        DashboardAction(key, key.value, tone, DesktopActionCommand(DASHBOARD_CONTEXT, key, "2026-06", "gas"))
        for key, tone in (
            (ActionKey.BILLED, ActionTone.SECONDARY),
            (ActionKey.PAY, ActionTone.SUCCESS),
            (ActionKey.SKIP, ActionTone.WARNING),
            (ActionKey.CANCEL_SKIP, ActionTone.WARNING),
        )
    )
    return DashboardScreen(
        period="2026-06",
        title="Поточний стан",
        reminders=(
            DashboardReminder("Увага", "Є борг", ReminderTone.WARNING),
            DashboardReminder("Дані", "Все добре", ReminderTone.INFO),
        ),
        cards=(
            DashboardCard(
                service_key="gas",
                title="Газ",
                description="Показник: 123",
                account_number="ABC",
                account_balance_display="Борг рахунку: 1.00 грн",
                status_label="Не сплачено",
                status_tone=StatusTone.UNPAID,
                amounts=amounts,
                actions=actions,
            ),
        ),
        show_quick_report=True,
        show_details=True,
        empty_message=None,
        selection_policy="one_per_service",
        selection_summary_label="Разом",
    )


def empty_dashboard_screen() -> DashboardScreen:
    return DashboardScreen(
        period="",
        title="Порожньо",
        reminders=(),
        cards=(),
        show_quick_report=False,
        show_details=False,
        empty_message="Немає даних",
        selection_policy="one_per_service",
        selection_summary_label="Разом",
    )


def status_tone_dashboard_screen() -> DashboardScreen:
    screen = maximal_dashboard_screen()
    base = screen.cards[0]
    cards = tuple(
        replace(
            base,
            service_key=tone.value,
            title=f"Статус {tone.value}",
            status_label=tone.value,
            status_tone=tone,
            amounts=(),
            actions=(),
        )
        for tone in StatusTone
    )
    return replace(screen, reminders=(), cards=cards)


EXPECTED_DASHBOARD_ACTION_CALLS = [
    ("action", DesktopActionCommand(DASHBOARD_CONTEXT, key, "2026-06", "gas"))
    for key in (
        ActionKey.BILLED,
        ActionKey.PAY,
        ActionKey.SKIP,
        ActionKey.CANCEL_SKIP,
    )
]
