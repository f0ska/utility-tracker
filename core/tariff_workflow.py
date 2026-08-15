from dataclasses import dataclass
from decimal import Decimal

from core.period_workflow import PeriodCalculationError
from core.tariff_dates import normalize_effective_date


@dataclass(frozen=True)
class RateUpdate:
    service_key: str
    component_key: str
    effective_from: str
    value: Decimal | None

    def validate(self) -> None:
        try:
            normalize_effective_date(self.effective_from)
        except ValueError as error:
            raise PeriodCalculationError(str(error)) from error
        if self.value is not None and (
            not self.value.is_finite() or self.value < 0
        ):
            raise PeriodCalculationError(
                "Tariff rate must be finite and non-negative"
            )


@dataclass(frozen=True)
class TariffMonthSnapshot:
    """The value inherited into a month and its explicit rows in that month."""

    inherited: Decimal | None
    rows: tuple[tuple[str, Decimal | None], ...]
    month_start: str

    def __post_init__(self):
        try:
            canonical_month = normalize_effective_date(self.month_start)
        except ValueError as error:
            raise PeriodCalculationError(str(error)) from error
        if canonical_month != self.month_start or not self.month_start.endswith("-01"):
            raise PeriodCalculationError("Tariff snapshot month must use YYYY-MM-01")
        next_month = _next_month(self.month_start[:7]) + "-01"
        previous = None
        for when, _value in self.rows:
            try:
                canonical = normalize_effective_date(when)
            except ValueError as error:
                raise PeriodCalculationError(str(error)) from error
            if canonical != when or not self.month_start <= when < next_month:
                raise PeriodCalculationError("Tariff snapshot row is outside its month")
            if previous is not None and when <= previous:
                raise PeriodCalculationError("Tariff snapshot rows must be strictly ordered")
            previous = when


@dataclass(frozen=True)
class TariffMonthPlan:
    rows: tuple[tuple[str, Decimal | None], ...]
    changed: bool


def plan_tariff_month(
    snapshot: TariffMonthSnapshot,
    effective_date: str,
    desired: Decimal | None,
) -> TariffMonthPlan:
    """Canonically replace one component's in-month override at ``effective_date``."""
    try:
        effective_date = normalize_effective_date(effective_date)
    except ValueError as error:
        raise PeriodCalculationError(str(error)) from error
    month_start = effective_date[:7] + "-01"
    if snapshot.month_start != month_start:
        raise PeriodCalculationError("Tariff date must belong to the snapshot month")
    next_month = _next_month(effective_date[:7]) + "-01"
    if not month_start <= effective_date < next_month:
        raise PeriodCalculationError("Tariff date must belong to its month")
    current = tuple(sorted(snapshot.rows))
    start_row = next((value for when, value in current if when == month_start), None)
    month_start_value = start_row if any(when == month_start for when, _ in current) else snapshot.inherited
    if effective_date == month_start:
        rows = ((month_start, desired),)
    else:
        rows = (() if not any(when == month_start for when, _ in current)
                else ((month_start, month_start_value),))
        if desired != month_start_value:
            rows += ((effective_date, desired),)
    return TariffMonthPlan(rows, current != rows)


def _next_month(month: str) -> str:
    year, value = map(int, month.split("-"))
    return f"{year + (value == 12):04d}-{(value % 12) + 1:02d}"
