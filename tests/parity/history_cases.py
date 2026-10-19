from application.desktop_contract import (
    ActionKey,
    ActionTone,
    HistoryAction,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)


class StubHistoryWorkflow:
    def __init__(self, screen: HistoryScreen):
        self.screen = screen

    def history(self) -> HistoryScreen:
        return self.screen


class RecordingHistoryCallbacks:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []

    def open_retained_history_details(self, period, context):
        self.retained = (period, context)
        self.open_history_details(period)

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


def empty_history_screen() -> HistoryScreen:
    return HistoryScreen(
        title="Історія платежів",
        periods=(),
        empty_message="Історія порожня",
        export_label="Експорт",
    )
