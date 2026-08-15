from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable

MONEY_QUANTUM = Decimal("0.01")
DecimalInput = Decimal | float | int | str


def _decimal(value: DecimalInput) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


@dataclass(frozen=True)
class MeteredCharge:
    """A tariff applied to consumption between two meter readings."""

    name: str
    current: DecimalInput | None
    previous: DecimalInput | None
    rate: DecimalInput


@dataclass(frozen=True)
class FixedCharge:
    """A fixed monetary charge, such as a subscription or HOA fee."""

    name: str
    amount: DecimalInput


@dataclass(frozen=True)
class UsageCharge:
    """A charge based on an explicit quantity, such as area or residents."""

    name: str
    quantity: DecimalInput
    rate: DecimalInput


@dataclass(frozen=True)
class BillingPlan:
    """All variable and fixed charge lines that make up one bill."""

    metered: tuple[MeteredCharge, ...] = ()
    usage: tuple[UsageCharge, ...] = ()
    fixed: tuple[FixedCharge, ...] = ()

    @classmethod
    def from_lines(
        cls,
        metered: Iterable[MeteredCharge] = (),
        usage: Iterable[UsageCharge] = (),
        fixed: Iterable[FixedCharge] = (),
    ) -> "BillingPlan":
        return cls(tuple(metered), tuple(usage), tuple(fixed))


@dataclass(frozen=True)
class ChargeResult:
    name: str
    amount: Decimal
    rate: Decimal
    consumption: Decimal | None = None
    interval_start: str | None = None
    interval_end: str | None = None


@dataclass(frozen=True)
class BillCalculation:
    total: Decimal
    lines: tuple[ChargeResult, ...]


def calculate_bill(plan: BillingPlan) -> BillCalculation:
    """Calculate a bill without depending on a GUI or persistence adapter.

    A missing reading produces zero consumption. A backwards reading is also
    clamped to zero, preserving the legacy application's behaviour. Every
    monetary line uses commercial half-up rounding before the total is summed,
    so displayed lines always reconcile with the bill total.
    """
    results: list[ChargeResult] = []

    for charge in plan.metered:
        if charge.current is None or charge.previous is None:
            consumption = Decimal("0")
        else:
            consumption = max(
                Decimal("0"),
                _decimal(charge.current) - _decimal(charge.previous),
            )
        amount = (consumption * _decimal(charge.rate)).quantize(
            MONEY_QUANTUM, rounding=ROUND_HALF_UP
        )
        results.append(ChargeResult(charge.name, amount, _decimal(charge.rate), consumption))

    for charge in plan.usage:
        quantity = _decimal(charge.quantity)
        amount = (quantity * _decimal(charge.rate)).quantize(
            MONEY_QUANTUM, rounding=ROUND_HALF_UP
        )
        results.append(ChargeResult(charge.name, amount, _decimal(charge.rate), quantity))

    for charge in plan.fixed:
        amount = _decimal(charge.amount).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
        results.append(ChargeResult(charge.name, amount, _decimal(charge.amount)))

    total = sum((line.amount for line in results), Decimal("0"))
    return BillCalculation(
        total=total.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
        lines=tuple(results),
    )
