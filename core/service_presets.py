"""Authoritative, framework-neutral definitions of built-in utility services.

The catalog rows are an implementation detail.  A preset is the versioned
definition from which those rows are materialized when an installation is
first configured.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class PresetChannel:
    key: str
    title: str
    unit: str
    sort_order: int
    show_unit: bool = False


@dataclass(frozen=True)
class PresetComponent:
    key: str
    title: str
    charge_kind: str
    channel_key: str | None
    sort_order: int
    unit: str = ""


@dataclass(frozen=True)
class ServicePreset:
    key: str
    version: int
    title: str
    billing_mode: str
    catalog_mode: str
    obligation_basis: str
    account_key: str
    reading_account_key: str
    reading_caption: str
    empty_description: str
    sort_order: int
    channels: tuple[PresetChannel, ...] = ()
    components: tuple[PresetComponent, ...] = ()


class PresetRegistry:
    def __init__(self, presets: tuple[ServicePreset, ...]):
        self._presets = tuple(presets)
        self._by_key = {preset.key: preset for preset in presets}
        self._validate()

    def _validate(self):
        if len(self._by_key) != len(self._presets):
            raise ValueError("Service preset keys must be unique")
        versions = {(preset.key, preset.version) for preset in self._presets}
        if len(versions) != len(self._presets) or any(p.version < 1 for p in self._presets):
            raise ValueError("Service preset versions must be unique positive values")
        account_reading_keys = {}
        for preset in self._presets:
            if not preset.account_key:
                raise ValueError("Service presets require an account key")
            existing = account_reading_keys.get(preset.account_key)
            if existing is not None and existing != preset.reading_account_key:
                raise ValueError("Incompatible shared account definition")
            account_reading_keys[preset.account_key] = preset.reading_account_key
            channel_keys = {channel.key for channel in preset.channels}
            if len(channel_keys) != len(preset.channels):
                raise ValueError(f"Duplicate channel in {preset.key}")
            component_keys = {component.key for component in preset.components}
            if len(component_keys) != len(preset.components):
                raise ValueError(f"Duplicate component in {preset.key}")
            unknown = {c.channel_key for c in preset.components if c.channel_key} - channel_keys
            if unknown:
                raise ValueError(f"Unknown component channel in {preset.key}")

    def all(self) -> tuple[ServicePreset, ...]:
        return self._presets

    def get(self, key: str | None) -> ServicePreset:
        if key is None:
            raise ValueError(f"Unknown service preset: {key}")
        try:
            return self._by_key[key]
        except KeyError as error:
            raise ValueError(f"Unknown service preset: {key}") from error


BUILT_IN_PRESETS = PresetRegistry((
    ServicePreset("electricity", 1, "Електрика", "calculated", "metered", "calculated", "electricity", "electricity", "Показники:", "Показники:", 0,
                  (PresetChannel("night", "Ніч", "кВт·год", 0), PresetChannel("day", "День", "кВт·год", 1)),
                  (PresetComponent("night", "Ніч", "metered", "night", 0), PresetComponent("day", "День", "metered", "day", 1))),
    ServicePreset("gas", 1, "Газ (Споживання)", "calculated", "metered", "calculated", "gas", "gas_dist", "Показник:", "Показник:", 1,
                  (PresetChannel("main", "Газ", "м³", 0),), (PresetComponent("usage", "Споживання", "metered", "main", 0),)),
    ServicePreset("gas_dist", 1, "Газ (Розподіл)", "calculated", "metered", "billed", "gas_dist", "gas_dist", "Обсяг:", "Обсяг:", 2,
                  (), (PresetComponent("distribution", "Розподіл", "quantity", None, 0, "м³"),)),
    ServicePreset("water", 1, "Водоканал", "calculated", "metered", "calculated", "water", "water", "Показник:", "Показник:", 3,
                  (PresetChannel("main", "Вода", "м³", 0),),
                  (PresetComponent("supply", "Водопостачання", "metered", "main", 0), PresetComponent("drainage", "Водовідведення", "metered", "main", 1), PresetComponent("subscription", "Абонплата", "fixed", None, 2))),
    ServicePreset("garbage", 1, "Вивіз сміття", "billed_only", "fixed", "billed", "garbage", "garbage", "", "Фіксований тариф", 4,
                  (), (PresetComponent("monthly", "Місячна плата", "fixed", None, 0),)),
))


def built_in_service_type_key(preset_key: str, preset_version: int) -> str | None:
    """Explicit legacy mapping; unknown versions/keys require user reconciliation."""
    if preset_version != 1:
        return None
    return {
        'electricity': 'electricity',
        'gas': 'gas',
        'gas_dist': 'gas',
        'water': 'cold_water',
        'garbage': 'waste',
    }.get(preset_key)
