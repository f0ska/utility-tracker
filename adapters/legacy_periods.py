from dataclasses import dataclass
from decimal import Decimal

from core.services import BillingMode, PaymentStatus, PeriodUtility


@dataclass(frozen=True)
class LegacyReadingMapping:
    field: str
    label: str = ""
    unit: str = ""


@dataclass(frozen=True)
class LegacyServiceMapping:
    key: str
    title: str
    prefix: str
    account_key: str
    billing_mode: BillingMode
    readings: tuple[LegacyReadingMapping, ...] = ()
    reading_caption: str = ""


CURRENT_SERVICE_MAPPINGS = (
    LegacyServiceMapping(
        "electricity", "Електрика", "elec", "electricity", BillingMode.METERED,
        readings=(
            LegacyReadingMapping("elec_night_reading", "Ніч"),
            LegacyReadingMapping("elec_day_reading", "День"),
        ),
        reading_caption="Показники:",
    ),
    LegacyServiceMapping(
        "gas", "Газ (Споживання)", "gas", "gas", BillingMode.METERED,
        readings=(LegacyReadingMapping("gas_reading"),), reading_caption="Показник:",
    ),
    LegacyServiceMapping(
        "gas_dist", "Газ (Розподіл)", "gas_dist", "gas", BillingMode.METERED,
        readings=(LegacyReadingMapping("gas_dist_volume", unit="м³"),), reading_caption="Обсяг:",
    ),
    LegacyServiceMapping(
        "water", "Водоканал", "water", "water", BillingMode.METERED,
        readings=(LegacyReadingMapping("water_reading"),), reading_caption="Показник:",
    ),
    LegacyServiceMapping(
        "garbage", "Вивіз сміття", "garbage", "garbage", BillingMode.BILLED_ONLY,
        reading_caption="Фіксований тариф",
    ),
)


def _money(value):
    return Decimal(str(value)) if value is not None else None


def _reading_description(record, mapping):
    if not mapping.readings:
        return mapping.reading_caption
    values = []
    for reading in mapping.readings:
        value = record.get(reading.field)
        if value is None:
            continue
        label = f"{reading.label} " if reading.label else ""
        unit = f" {reading.unit}" if reading.unit else ""
        values.append(f"{label}{value}{unit}")
    return f"{mapping.reading_caption} {' | '.join(values)}" if values else mapping.reading_caption


def legacy_period_utilities(record, accounts, mappings=CURRENT_SERVICE_MAPPINGS):
    """Adapt one wide legacy period record into typed utility projections."""
    utilities = []
    for mapping in mappings:
        prefix = mapping.prefix
        utilities.append(PeriodUtility(
            key=mapping.key,
            title=mapping.title,
            description=_reading_description(record, mapping),
            account_number=accounts.get(mapping.account_key, ""),
            calculated=_money(record.get(f"{prefix}_calculated")),
            billed=_money(record.get(f"{prefix}_billed")),
            paid=_money(record.get(f"{prefix}_paid")) or Decimal("0"),
            payment_status=PaymentStatus(record.get(f"{prefix}_paid_status") or 0),
            billing_mode=mapping.billing_mode,
        ))
    return tuple(utilities)
