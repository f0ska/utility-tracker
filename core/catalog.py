from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from core.services import BillingMode


class ChargeKind(Enum):
    METERED = "metered"
    FIXED = "fixed"
    QUANTITY = "quantity"


@dataclass(frozen=True)
class MeterChannelDefinition:
    key: str
    title: str
    unit: str
    show_unit: bool = False


@dataclass(frozen=True)
class TariffRateDefinition:
    effective_from: str
    value: Decimal | None


@dataclass(frozen=True)
class TariffComponentDefinition:
    key: str
    title: str
    kind: ChargeKind
    unit: str = ""
    channel_key: str | None = None
    rates: tuple[TariffRateDefinition, ...] = ()


@dataclass(frozen=True)
class UtilityDefinition:
    key: str
    title: str
    billing_mode: BillingMode
    account_number: str = ""
    account_key: str = ""
    reading_account_key: str = ""
    reading_caption: str = ""
    empty_description: str = ""
    sort_order: int = 0
    active: bool = True
    channels: tuple[MeterChannelDefinition, ...] = ()
    components: tuple[TariffComponentDefinition, ...] = ()

    preset_key: str | None = None
    preset_version: int | None = None
    household_id: str | None = None

    def __post_init__(self):
        if not self.account_key:
            object.__setattr__(self, "account_key", self.key)
        if not self.reading_account_key:
            object.__setattr__(self, "reading_account_key", self.account_key)
