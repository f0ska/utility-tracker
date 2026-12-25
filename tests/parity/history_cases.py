from dataclasses import replace

from application.desktop.contract import (
    ActionKey,
    ActionTone,
    DesktopActionCommand,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)
from core.households import HouseholdContext

HISTORY_CONTEXT = HouseholdContext("household", "history", 1)


class StubHistoryWorkflow:
    def __init__(self, screen: HistoryScreen):
        self.screen = screen
        self.context: HouseholdContext | None = None

    def history(self) -> HistoryScreen:
        return self.screen


class RecordingHistoryCallbacks:
    def __init__(self):
        self.calls: list[tuple[object, ...]] = []

    def open_retained_history_details(self, period, context):
        self.retained = (period, context)
        self.open_history_details(period)

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None:
        self.calls.append(("action", command))

    def open_retained_history_export(self, context):
        self.retained = context
        self.open_history_export()

    def open_history_details(self, period: str) -> None:
        self.calls.append(("details", period))

    def open_history_export(self) -> None:
        self.calls.append(("export",))


def maximal_history_screen() -> HistoryScreen:
    summaries = tuple(
        HistoryServiceSummary(
            f"Послуга <{tone.value}>",
            f"Статус & {tone.value}",
            tone,
        )
        for tone in StatusTone
    ) + (
        HistoryServiceSummary("Послуга <кредит>", "Покрито переплатою", StatusTone.PAID,
                              covered_by_credit=True),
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
                        DesktopActionCommand(HISTORY_CONTEXT, ActionKey.DETAILS, "2026-06", ""),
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
                        "Перевірити",
                        ActionTone.WARNING,
                        DesktopActionCommand(HISTORY_CONTEXT, ActionKey.DETAILS, "2026-05", ""),
                    ),
                ),
                payment_targets=(
                    HistoryAction(
                        ActionKey.PAY,
                        "Сплатити · Газ",
                        ActionTone.SUCCESS,
                        DesktopActionCommand(HISTORY_CONTEXT, ActionKey.PAY, "2026-05", "gas"),
                    ),
                ),
            ),
        ),
        empty_message=None,
        export_label="Експорт",
    )


def paged_history_screen(count: int, context: HouseholdContext | None = None) -> HistoryScreen:
    """Periods «Month 00», «Month 01» … whose details command keeps the screen context."""
    screen = maximal_history_screen()
    template = screen.periods[0]
    return replace(
        screen, context=context, empty_message=None if count else "Історія порожня",
        periods=tuple(
            replace(template, period=f"period-{i:02}", title=f"Month {i:02}", actions=(replace(
                template.actions[0],
                command=DesktopActionCommand(context or HISTORY_CONTEXT, ActionKey.DETAILS, f"period-{i:02}", ""),
            ),))
            for i in range(count)
        ),
    )


def misplaced_payment_action() -> HistoryAction:
    return HistoryAction(
        ActionKey.PAY, "Сплатити", ActionTone.SUCCESS,
        DesktopActionCommand(HISTORY_CONTEXT, ActionKey.PAY, "2026-06", "gas"),
    )


def empty_history_screen() -> HistoryScreen:
    return HistoryScreen(
        title="Історія платежів",
        periods=(),
        empty_message="Історія порожня",
        export_label="Експорт",
    )
