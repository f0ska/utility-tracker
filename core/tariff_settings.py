from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum


class TariffSettingKind(Enum):
    RATE = "rate"
    QUANTITY_DEFAULT = "quantity_default"


class TariffSettingOwner(Enum):
    LEGACY_RATE = "legacy_rate"
    NORMALIZED_RATE = "normalized_rate"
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

    @property
    def owner(self):
        if self.kind is TariffSettingKind.QUANTITY_DEFAULT:
            return TariffSettingOwner.QUANTITY_DEFAULT
        if self.legacy_key is not None:
            return TariffSettingOwner.LEGACY_RATE
        return TariffSettingOwner.NORMALIZED_RATE


def collect_tariff_setting_changes(entries):
    """Return owner-aware changes from ``(setting, raw_text)`` pairs."""
    changes = []
    for setting, raw_text in entries:
        text = raw_text.strip()
        if not text:
            if setting.value is None:
                continue
            if setting.owner is TariffSettingOwner.NORMALIZED_RATE:
                changes.append((setting, None))
                continue
            raise ValueError(f"Значення не може бути порожнім: {setting.title}")
        try:
            value = Decimal(text.replace(",", "."))
        except InvalidOperation as error:
            raise ValueError(f"Некоректне значення: {setting.title}") from error
        if not value.is_finite() or value < 0:
            raise ValueError(f"Некоректне значення: {setting.title}")
        if value != setting.value:
            changes.append((setting, value))
    return tuple(changes)
