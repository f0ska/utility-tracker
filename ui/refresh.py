from collections.abc import Iterable
from typing import Protocol

from application import RefreshTarget


class RefreshHost(Protocol):
    active_tab: str
    details_period: str | None
    details_origin: str

    def refresh_meters(self) -> None: ...

    def refresh_accounts(self) -> None: ...

    def refresh_dashboard(self) -> None: ...

    def refresh_history(self) -> None: ...

    def refresh_tariffs(self) -> None: ...

    def show_details_view(self, period: str, origin: str = "dashboard") -> None: ...


def apply_refreshes(
    host: RefreshHost,
    targets: Iterable[RefreshTarget],
) -> None:
    """Apply workflow refresh effects once, in a stable shell-level order."""
    requested = frozenset(targets)
    if RefreshTarget.METERS in requested:
        host.refresh_meters()
    handlers = (
        (RefreshTarget.ACCOUNTS, host.refresh_accounts),
        (RefreshTarget.DASHBOARD, host.refresh_dashboard),
        (RefreshTarget.HISTORY, host.refresh_history),
        (RefreshTarget.TARIFFS, host.refresh_tariffs),
    )
    for target, handler in handlers:
        if target in requested:
            handler()

    if (
        RefreshTarget.DETAILS in requested
        and host.active_tab == "details"
        and host.details_period is not None
    ):
        host.show_details_view(host.details_period, host.details_origin)
