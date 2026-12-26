from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class BillingMode(Enum):
    METERED = "metered"
    FIXED = "fixed"
    BILLED_ONLY = "billed_only"


@dataclass(frozen=True)
class PeriodUtility:
    """Framework-neutral utility projection for a single period."""

    key: str
    title: str
    description: str
    account_number: str
    account_key: str
    calculated: Decimal | None
    billed: Decimal | None
    billing_mode: BillingMode
    reading_account_number: str = ""
    reading_account_key: str = ""
