from dataclasses import dataclass
from decimal import Decimal

from core.settlement import AccountSettlement


@dataclass(frozen=True)
class PaymentFact:
    id: int
    period: str
    service_key: str
    amount: Decimal
    paid_date: str | None


@dataclass(frozen=True)
class BalanceAdjustmentFact:
    id: int
    period: str
    amount: Decimal
    reason: str


@dataclass(frozen=True)
class HouseholdLedgerFact:
    fact_id: str
    month: str
    amount: Decimal
    paid_date: str | None = None
    source_month: str | None = None
    service_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class HouseholdHistoryReversal:
    reason: str
    created_at: str


@dataclass(frozen=True)
class HouseholdHistoryFact:
    kind: str
    fact_id: str
    household_id: str
    account_id: str
    effective_month: str
    amount: Decimal
    paid_date: str | None
    reason: str | None
    source_month: str | None
    service_id: str | None
    created_at: str
    reversal: HouseholdHistoryReversal | None = None


@dataclass(frozen=True)
class HouseholdHistoryCharge:
    month: str
    service_id: str
    account_id: str
    title: str
    payment_account_text: str | None
    plan_id: str | None
    service_type_id: str | None
    provider_id: str | None
    skipped: bool = False
    catalog_service_id: str | None = None
    catalog_service_title: str | None = None


@dataclass(frozen=True)
class HouseholdHistoryAccount:
    account_id: str
    title: str
    supplier_account_id: str | None
    account_number: str
    provider_id: str | None
    provider_name: str | None
    agreements: tuple[tuple[str, str], ...]
    settlement: 'AccountSettlement'


@dataclass(frozen=True)
class HouseholdHistorySnapshot:
    accounts: tuple[HouseholdHistoryAccount, ...]
    charges: tuple[HouseholdHistoryCharge, ...]
    facts: tuple[HouseholdHistoryFact, ...]
    service_types: tuple[tuple[str, str], ...]
    providers: tuple[tuple[str, str], ...]
