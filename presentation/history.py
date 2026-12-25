"""History rules both desktops render: paging, supported commands and summary colours."""
from application.desktop.contract import (
    ActionKey,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)
from core.households import HouseholdContext

PERIODS_PER_PAGE = 12
PREVIOUS_PAGE_CAPTION = "Попередня"
NEXT_PAGE_CAPTION = "Наступна"

_STATUS_INK = {
    StatusTone.NEUTRAL: "secondary_ink",
    StatusTone.PREPAID: "warning_ink",
    StatusTone.UNPAID: "danger_ink",
    StatusTone.WARNING: "warning_ink",
}


def paid_total_caption(period: HistoryPeriod) -> str:
    return f"Сплачено: {period.paid_total_display}"


def summary_ink(summary: HistoryServiceSummary) -> str:
    """Palette role of a service status in a period summary."""
    if summary.tone is StatusTone.PAID:
        return "success_ink" if summary.covered_by_credit else "ink"
    return _STATUS_INK[summary.tone]


def validate_history(screen: HistoryScreen) -> None:
    for period in screen.periods:
        for item in period.actions:
            if item.key is not ActionKey.DETAILS:
                raise ValueError(f"Unsupported history action: {item.key!r}")


class HistoryPager:
    """The shown page, kept while the workspace stays the same and the page exists."""

    def __init__(self) -> None:
        self._context: HouseholdContext | None = None
        self._page = 0
        self._count = 1

    def show(
        self, screen: HistoryScreen, context: HouseholdContext | None, *, restart: bool = False,
    ) -> tuple[HistoryPeriod, ...]:
        """Return the periods of the current page of a freshly read screen."""
        if restart or context != self._context:
            self._page = 0
        self._context = context
        self._count = max(1, -(-len(screen.periods) // PERIODS_PER_PAGE))
        self._page = min(self._page, self._count - 1)
        start = self._page * PERIODS_PER_PAGE
        return screen.periods[start:start + PERIODS_PER_PAGE]

    def turn(self, offset: int) -> None:
        self._page += offset

    @property
    def needed(self) -> bool:
        return self._count > 1

    @property
    def caption(self) -> str:
        return f"Сторінка {self._page + 1} з {self._count}"

    @property
    def has_previous(self) -> bool:
        return self._page > 0

    @property
    def has_next(self) -> bool:
        return self._page + 1 < self._count
