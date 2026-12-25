import re
from calendar import monthrange
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from typing import TypeAlias, cast

from core.billing import (
    MONEY_QUANTUM,
    BillCalculation,
    BillingPlan,
    ChargeResult,
    FixedCharge,
    MeteredCharge,
    UsageCharge,
    calculate_bill,
)
from core.catalog import ChargeKind, TariffRateDefinition, UtilityDefinition
from core.metering import MeasurementStream, MeterEpisode
from core.services import BillingMode
from core.tariff_dates import normalize_effective_date


@dataclass(frozen=True)
class NamedValue:
    key: str
    value: Decimal | None


@dataclass(frozen=True)
class AmountUpdate:
    value: Decimal | None


@dataclass(frozen=True)
class UtilityPeriodInput:
    service_key: str
    readings: tuple[NamedValue, ...] = ()
    quantities: tuple[NamedValue, ...] = ()
    billed: AmountUpdate | None = None


def validate_monthly_amount(period_input: UtilityPeriodInput) -> Decimal:
    """Require this month's provider amount, including an explicit zero."""
    amount = period_input.billed.value if period_input.billed is not None else None
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
        raise PeriodCalculationError('Monthly amount must be a finite nonnegative Decimal')
    if period_input.readings or period_input.quantities:
        raise PeriodCalculationError('Monthly amount cannot have consumption inputs')
    return amount


@dataclass(frozen=True)
class ChargeLineSnapshot:
    component_key: str
    title: str
    kind: ChargeKind
    unit: str
    quantity: Decimal | None
    rate: Decimal
    amount: Decimal
    interval_start: str | None = None
    interval_end: str | None = None


@dataclass(frozen=True)
class MeterReadingSnapshot:
    channel_key: str
    title: str
    unit: str
    value: Decimal
    previous: Decimal | None = None


@dataclass(frozen=True)
class EpisodeChargeProvenance:
    household_id: str
    stream: MeasurementStream
    episodes: tuple[MeterEpisode, ...]
    first_month: str
    revision: int
    # component id, key, kind, measurement channel id
    components: tuple[tuple[int, str, str, int | None, str | None], ...]
    # legacy id, input key, title, unit, stream channel id
    channel_aliases: tuple[tuple[int, str, str, str, str], ...]
    channel_quantities: tuple[NamedValue, ...]
    metered_quantities: tuple[NamedValue, ...]
    submission_episode_id: str | None
    submission_readings: tuple[MeterReadingSnapshot, ...]


class CalculationDetailsStatus(Enum):
    SNAPSHOT = "snapshot"
    NOT_APPLICABLE = "not_applicable"
    UNAVAILABLE_LEGACY = "unavailable_legacy"


@dataclass(frozen=True)
class UtilityBillDetails:
    """One historical bill.

    Charge lines are immutable billing snapshots. Utility title and account
    number are current display metadata, matching the rest of the application.
    """

    period: str
    service_key: str
    title: str
    account_number: str
    billing_mode: BillingMode
    readings: tuple[MeterReadingSnapshot, ...]
    lines: tuple[ChargeLineSnapshot, ...]
    calculation_details: CalculationDetailsStatus
    calculated: Decimal | None
    billed: Decimal | None
    active_channel_keys: tuple[str, ...] = ()
    account_key: str = ""
    reading_account_number: str = ""
    reading_account_key: str = ""
    episode_provenance: EpisodeChargeProvenance | None = None


@dataclass(frozen=True)
class PeriodBillDetails:
    period: str
    utilities: tuple[UtilityBillDetails, ...]
    calculated_total: Decimal
    billed_total: Decimal | None


@dataclass(frozen=True)
class BilledUpdate:
    service_key: str
    amount: Decimal | None

    def validate(self) -> None:
        if self.amount is not None and (
            not self.amount.is_finite() or self.amount < 0
        ):
            raise PeriodCalculationError(
                "Billed amount must be finite and non-negative"
            )


class PeriodCalculationError(ValueError):
    pass


RateInterval: TypeAlias = tuple[date, date, Decimal]


class IncompleteMeterReadingsError(PeriodCalculationError):
    pass


def validate_complete_meter_readings(
    channel_keys: Mapping[str, str] | Iterable[str],
    readings: Iterable[NamedValue],
) -> None:
    """Require all configured channels when any channel has a reading."""
    if isinstance(channel_keys, Mapping):
        channel_labels = cast(Mapping[str, str], channel_keys)
    else:
        channel_labels = {key: key for key in channel_keys}
    channel_keys = tuple(channel_labels)
    values = {item.key: item.value for item in readings}
    present = {key for key in channel_keys if values.get(key) is not None}
    if present and len(present) != len(channel_keys):
        missing = [channel_labels[key] for key in channel_keys if key not in present]
        raise IncompleteMeterReadingsError(
            "Заповніть показники всіх зон лічильника. "
            f"Відсутні: {', '.join(missing)}"
        )


def calculate_utility_period(
    period: str,
    definition: UtilityDefinition,
    period_input: UtilityPeriodInput,
    previous_readings: tuple[NamedValue, ...] = (),
    *,
    metered_quantities: tuple[NamedValue, ...] | None = None,
    agreement_interval: tuple[date, date] | None = None,
) -> BillCalculation | None:
    """Calculate one utility payment from catalog metadata and period values."""
    validate_period(period)
    if definition.key != period_input.service_key:
        raise PeriodCalculationError("Utility definition and input keys do not match")
    explicit: dict[str, Decimal] | None = None
    if metered_quantities is not None:
        if period_input.readings or previous_readings:
            raise PeriodCalculationError("Metered quantities and readings are ambiguous sources")
        explicit = {}
        for item in metered_quantities:
            if item.key in explicit:
                raise PeriodCalculationError(f"Duplicate metered quantity: {item.key}")
            if not isinstance(item.value, Decimal) or not item.value.is_finite() or item.value < 0:
                raise PeriodCalculationError(f"Metered quantity must be a finite nonnegative Decimal: {item.key}")
            explicit[item.key] = item.value
        expected = {component.key for component in definition.components if component.kind is ChargeKind.METERED}
        if explicit.keys() != expected:
            raise PeriodCalculationError("Metered quantities must cover exactly the metered components")
    if definition.billing_mode is BillingMode.BILLED_ONLY:
        return None
    if not definition.components:
        raise PeriodCalculationError(
            f"Calculated utility has no billing components: {definition.key}"
        )

    readings = _values(period_input.readings, "reading")
    previous = _values(previous_readings, "previous reading")
    quantities = _values(period_input.quantities, "quantity")
    channel_keys = {channel.key for channel in definition.channels}
    unknown_readings = readings.keys() - channel_keys
    if unknown_readings:
        raise PeriodCalculationError(
            f"Unknown meter channels: {', '.join(sorted(unknown_readings))}"
        )
    unknown_previous = previous.keys() - channel_keys
    if unknown_previous:
        raise PeriodCalculationError(
            f"Unknown previous meter channels: {', '.join(sorted(unknown_previous))}"
        )
    validate_complete_meter_readings(
        {channel.key: channel.title for channel in definition.channels},
        period_input.readings,
    )
    quantity_keys = {
        component.key for component in definition.components
        if component.kind is ChargeKind.QUANTITY
    }
    unknown_quantities = quantities.keys() - quantity_keys
    if unknown_quantities:
        raise PeriodCalculationError(
            f"Unknown quantity components: {', '.join(sorted(unknown_quantities))}"
        )

    year, month = map(int, period.split("-"))
    month_start = date(year, month, 1)
    month_days = monthrange(year, month)[1]
    month_end = month_start + timedelta(days=month_days)
    if agreement_interval is not None:
        start, end = agreement_interval
        if not month_start <= start < end <= month_end:
            raise PeriodCalculationError("Agreement interval must lie within the billing month")
    else:
        start, end = month_start, month_end
    partial = (start, end) != (month_start, month_end)

    metered: list[MeteredCharge] = []
    usage: list[UsageCharge] = []
    fixed: list[FixedCharge] = []
    split_lines: list[ChargeResult] = []
    for component in definition.components:
        intervals = _rate_intervals(component.key, component.rates, period, start, end)
        rate = intervals[0][2]
        split = partial or len(intervals) > 1
        if component.kind is ChargeKind.METERED:
            if not component.channel_key:
                raise PeriodCalculationError(
                    f"Metered component has no channel: {component.key}"
                )
            if explicit is not None:
                consumption = explicit[component.key]
                if split:
                    split_lines.extend(_split_component(component.key, consumption, intervals, False))
                else:
                    usage.append(UsageCharge(component.key, consumption, rate))
                continue
            current = readings.get(component.channel_key)
            before = previous.get(component.channel_key)
            consumption = Decimal("0") if current is None or before is None else max(Decimal("0"), current - before)
            if split:
                split_lines.extend(_split_component(component.key, consumption, intervals, False))
            else:
                metered.append(MeteredCharge(component.key, current, before, rate))
        elif component.kind is ChargeKind.QUANTITY:
            quantity = quantities.get(component.key)
            if quantity is None:
                raise PeriodCalculationError(
                    f"Quantity is required for component: {component.key}"
                )
            if split:
                split_lines.extend(_split_component(component.key, quantity, intervals, False))
            else:
                usage.append(UsageCharge(component.key, quantity, rate))
        else:
            if split:
                split_lines.extend(_split_component(component.key, None, intervals, True, month_days=month_days))
            else:
                fixed.append(FixedCharge(component.key, rate))

    ordinary = calculate_bill(BillingPlan.from_lines(metered, usage, fixed))
    component_order = {component.key: index for index, component in enumerate(definition.components)}
    lines = tuple(sorted(
        ordinary.lines + tuple(split_lines),
        key=lambda line: (component_order[line.name], line.interval_start or ""),
    ))
    total = sum((line.amount for line in lines), Decimal("0"))
    return BillCalculation(total, lines)


def _rate_intervals(
    component_key: str,
    rates: Sequence[TariffRateDefinition],
    period: str,
    start: date,
    end: date,
) -> list[RateInterval]:
    normalized: list[tuple[str, Decimal | None]] = sorted(
        (normalize_effective_date(rate.effective_from), rate.value) for rate in rates
    )
    applicable = [(when, value) for when, value in normalized if when <= start.isoformat()]
    if not applicable:
        raise PeriodCalculationError(f"No tariff for component {component_key} in {period}")
    if applicable[-1][1] is None:
        raise PeriodCalculationError(f"Tariff is unavailable for component {component_key} in {period}")
    initial_rate = applicable[-1][1]
    assert initial_rate is not None
    points: list[tuple[date, Decimal]] = [(start, initial_rate)]
    for when, value in normalized:
        changed = date.fromisoformat(when)
        if start < changed < end:
            if value is None:
                raise PeriodCalculationError(f"Tariff is unavailable for component {component_key} in {period}")
            if value == points[-1][1]:
                continue
            points.append((changed, value))
    result: list[RateInterval] = []
    for index, (begin, value) in enumerate(points):
        finish = points[index + 1][0] if index + 1 < len(points) else end
        result.append((begin, finish, value))
    return result


def split_component_amounts(
    quantity: Decimal, segments: Sequence[tuple[int, Decimal]], total_days: int,
) -> tuple[Decimal, ...]:
    """Price consecutive (days, rate) segments of one component.

    Each amount is the step between running totals rounded half up, so the
    amounts always add up to the component's exact total rounded once. Division
    comes last because daily quantities are usually repeating decimals.
    """
    amounts: list[Decimal] = []
    weighted = charged = Decimal(0)
    for days, rate in segments:
        weighted += quantity * rate * days
        running = (weighted / total_days).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
        amounts.append(running - charged)
        charged = running
    return tuple(amounts)


def _split_component(
    name: str,
    quantity: Decimal | None,
    intervals: Sequence[RateInterval],
    fixed: bool,
    *,
    month_days: int | None = None,
) -> list[ChargeResult]:
    total_days = sum((finish - start).days for start, finish, _rate in intervals)
    if fixed:
        quantity, divisor = Decimal(1), month_days or total_days
    else:
        assert quantity is not None
        divisor = total_days
    amounts = split_component_amounts(
        quantity, [((finish - start).days, rate) for start, finish, rate in intervals], divisor,
    )
    result: list[ChargeResult] = []
    for (start, finish, rate), amount in zip(intervals, amounts, strict=True):
        allocated = None if fixed else quantity * Decimal((finish - start).days) / Decimal(total_days)
        result.append(ChargeResult(
            name, amount, rate,
            allocated, start.isoformat(), (finish - timedelta(days=1)).isoformat(),
        ))
    return result


def _values(
    items: Iterable[NamedValue],
    label: str,
) -> dict[str, Decimal | None]:
    result: dict[str, Decimal | None] = {}
    for item in items:
        if item.key in result:
            raise PeriodCalculationError(f"Duplicate {label}: {item.key}")
        if item.value is not None and (
            not item.value.is_finite() or item.value < 0
        ):
            raise PeriodCalculationError(
                f"{label.capitalize()} must be a finite non-negative decimal: {item.key}"
            )
        result[item.key] = item.value
    return result


def validate_period(period: str | None) -> None:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period or ""):
        raise PeriodCalculationError("Period must use YYYY-MM")
