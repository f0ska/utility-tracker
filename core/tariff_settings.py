from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum


class TariffSettingKind(Enum):
    RATE = "rate"
    QUANTITY_DEFAULT = "quantity_default"


class TariffSettingOwner(Enum):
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
    account_key: str = ""

    @property
    def owner(self) -> TariffSettingOwner:
        if self.kind is TariffSettingKind.QUANTITY_DEFAULT:
            return TariffSettingOwner.QUANTITY_DEFAULT
        return TariffSettingOwner.NORMALIZED_RATE


TariffSettingChange = tuple[TariffSetting, Decimal | None]


def collect_tariff_setting_changes(
    entries: Iterable[tuple[TariffSetting, str]],
) -> tuple[TariffSettingChange, ...]:
    """Return owner-aware changes from ``(setting, raw_text)`` pairs."""
    changes: list[TariffSettingChange] = []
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
