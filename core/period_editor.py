from dataclasses import dataclass
from decimal import Decimal

from core.services import BillingMode


@dataclass(frozen=True)
class PeriodField:
    key: str
    title: str
    unit: str
    value: Decimal | None
    default: Decimal | None = None
    required: bool = False
    editable: bool = True
    lock_reason: str | None = None


@dataclass(frozen=True)
class UtilityPeriodEditor:
    service_key: str
    title: str
    billing_mode: BillingMode
    readings: tuple[PeriodField, ...] = ()
    quantities: tuple[PeriodField, ...] = ()
    billed: Decimal | None = None
    billed_editable: bool = False
    can_edit: bool = True
    exists_in_period: bool = False
    episode_accounting: bool = False


@dataclass(frozen=True)
class PeriodEditor:
    period: str
    effective_period: str
    utilities: tuple[UtilityPeriodEditor, ...]
    period_pattern: str = "YYYY-MM"
    meter_groups_must_be_complete: bool = True
    expected_metering_context: tuple[object, ...] | None = None
