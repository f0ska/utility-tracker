import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import cast

from core.billing import (
    BillCalculation,
    BillingPlan,
    FixedCharge,
    MeteredCharge,
    UsageCharge,
    calculate_bill,
)
from core.catalog import ChargeKind, TariffRateDefinition, UtilityDefinition
from core.services import BillingMode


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


@dataclass(frozen=True)
class ChargeLineSnapshot:
    component_key: str
    title: str
    kind: ChargeKind
    unit: str
    quantity: Decimal | None
    rate: Decimal
    amount: Decimal


@dataclass(frozen=True)
class MeterReadingSnapshot:
    channel_key: str
    title: str
    unit: str
    value: Decimal
    previous: Decimal | None = None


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
) -> BillCalculation | None:
    """Calculate one utility payment from catalog metadata and period values."""
    validate_period(period)
    if definition.key != period_input.service_key:
        raise PeriodCalculationError("Utility definition and input keys do not match")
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

    metered: list[MeteredCharge] = []
    usage: list[UsageCharge] = []
    fixed: list[FixedCharge] = []
    for component in definition.components:
        rate = _effective_rate(component.key, component.rates, period)
        if component.kind is ChargeKind.METERED:
            if not component.channel_key:
                raise PeriodCalculationError(
                    f"Metered component has no channel: {component.key}"
                )
            metered.append(MeteredCharge(
                component.key,
                readings.get(component.channel_key),
                previous.get(component.channel_key),
                rate,
            ))
        elif component.kind is ChargeKind.QUANTITY:
            quantity = quantities.get(component.key)
            if quantity is None:
                raise PeriodCalculationError(
                    f"Quantity is required for component: {component.key}"
                )
            usage.append(UsageCharge(component.key, quantity, rate))
        else:
            fixed.append(FixedCharge(component.key, rate))

    return calculate_bill(BillingPlan.from_lines(metered, usage, fixed))


def _effective_rate(
    component_key: str,
    rates: Sequence[TariffRateDefinition],
    period: str,
) -> Decimal:
    applicable = [rate for rate in rates if rate.effective_from <= period]
    if not applicable:
        raise PeriodCalculationError(
            f"No tariff for component {component_key} in {period}"
        )
    selected = max(applicable, key=lambda rate: rate.effective_from)
    if selected.value is None:
        raise PeriodCalculationError(
            f"Tariff is unavailable for component {component_key} in {period}"
        )
    return selected.value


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
