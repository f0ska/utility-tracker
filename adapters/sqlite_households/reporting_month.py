"""Reporting horizon for household configuration changes."""
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from core.households import HouseholdError


def earliest_desktop_month(desktop_clock: Callable[[], date] | None) -> str | None:
    if desktop_clock is None:
        return None
    today = desktop_clock()
    return (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]


def require_reporting_month(desktop_clock: Callable[[], date] | None, month: str) -> None:
    now = (desktop_clock or (lambda: datetime.now(ZoneInfo('Europe/Kyiv'))))()
    if isinstance(now, datetime) and now.tzinfo is not None:
        now = now.astimezone(ZoneInfo('Europe/Kyiv'))
    reporting_month = (now.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    if month != reporting_month:
        raise HouseholdError('Показники можна подавати лише за попередній календарний місяць')
