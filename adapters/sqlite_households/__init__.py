"""SQLite implementation of the household storage contract."""

from .accounts import AccountOperations
from .catalogue import CatalogueOperations
from .collection import (
    assert_scheduled_resource_scopes,
    retain_closed_account_months,
    terminal_today,
)
from .legacy_configuration import LegacyConfigurationOperations
from .payment_accounts import PaymentAccountOperations
from .plans import PlanOperations
from .subscriptions import SubscriptionOperations
from .workspace import WorkspaceOperations


class SQLiteHouseholds(
    WorkspaceOperations,
    AccountOperations,
    PaymentAccountOperations,
    CatalogueOperations,
    PlanOperations,
    SubscriptionOperations,
    LegacyConfigurationOperations,
):
    """Compose household operations around one connection and clock policy."""

    def _before_write(self, conn):
        retain_closed_account_months(conn, terminal_today(self._desktop_clock))

    def _before_commit(self, conn):
        today = terminal_today(self._desktop_clock)
        assert_scheduled_resource_scopes(conn, today)
        retain_closed_account_months(conn, today)
