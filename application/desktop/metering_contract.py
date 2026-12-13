"""Immutable, read-only meter preparation contracts; no activation token."""
from dataclasses import dataclass
from typing import Literal

from application.household_storage import HouseholdMeterConfiguration
from core.households import HouseholdContext, HouseholdService
from core.metering_records import (
    StreamSnapshot,
)
from core.service_presets import ServicePreset
from core.utility_configuration import ServiceType


@dataclass(frozen=True)
class MeteringSource:
    stream_id: str
    channel_id: str
    label: str
    unit: str


@dataclass(frozen=True)
class HouseholdMeterService:
    service: HouseholdService
    preset: ServicePreset | None
    service_type: ServiceType | None = None
    origin: Literal['legacy', 'explicit'] = 'legacy'
    has_explicit_measurement: bool = False


@dataclass(frozen=True)
class HouseholdMeteringScreen:
    context: HouseholdContext
    household_id: str
    services: tuple[HouseholdMeterService, ...]
    streams: tuple[StreamSnapshot, ...]
    sources: tuple[MeteringSource, ...]
    meters: tuple[HouseholdMeterConfiguration, ...] = ()
