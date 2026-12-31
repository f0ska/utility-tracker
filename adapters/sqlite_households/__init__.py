"""SQLite implementation of the household storage contract."""

from datetime import date
from typing import cast

from .accounts import AccountOperations
from .catalogue import CatalogueOperations
from .collection import (
    assert_scheduled_resource_scopes,
    retain_closed_account_months,
    terminal_today,
)
from .payment_accounts import PaymentAccountOperations
from .plans import PlanOperations
from .reporting_month import (
    ReportingOperations,
    reporting_schedules,
    reporting_today,
    retain_reporting_schedule_changes,
)
from .subscriptions import SubscriptionOperations
from .workspace import WorkspaceOperations


class SQLiteHouseholds(
    WorkspaceOperations,
    ReportingOperations,
    AccountOperations,
    PaymentAccountOperations,
    CatalogueOperations,
    PlanOperations,
    SubscriptionOperations,
):
    """Compose household operations around one connection and clock policy."""

    def _before_write(self, conn):
        retain_closed_account_months(conn, terminal_today(self._desktop_clock))
        today = reporting_today(self._desktop_clock)
        return today, reporting_schedules(conn, today)

    def _before_commit(self, conn, write_state: object) -> None:
        reporting_date, before = cast(tuple[date, dict[str, tuple[object, str | None]]], write_state)
        retain_reporting_schedule_changes(conn, reporting_date, before)
        today = terminal_today(self._desktop_clock)
        assert_scheduled_resource_scopes(conn, today)
        retain_closed_account_months(conn, today)
