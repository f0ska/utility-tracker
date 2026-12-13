"""Reporting horizon for household configuration changes."""
from collections.abc import Callable
from datetime import date, timedelta


def earliest_desktop_month(desktop_clock: Callable[[], date] | None) -> str | None:
    if desktop_clock is None:
        return None
    today = desktop_clock()
    return (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
