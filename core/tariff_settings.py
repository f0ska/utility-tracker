from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class TariffSettingKind(Enum):
    RATE = "rate"
    QUANTITY_DEFAULT = "quantity_default"


@dataclass(frozen=True)
class TariffSetting:
    kind: TariffSettingKind
    service_key: str
    component_key: str
    title: str
    unit: str
    value: Decimal | None
    legacy_key: str | None = None
