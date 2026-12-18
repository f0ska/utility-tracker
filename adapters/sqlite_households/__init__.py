"""SQLite implementation of the household storage contract."""

from .accounts import AccountOperations
from .catalogue import CatalogueOperations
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
