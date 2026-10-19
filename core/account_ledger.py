from dataclasses import dataclass
from decimal import Decimal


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
