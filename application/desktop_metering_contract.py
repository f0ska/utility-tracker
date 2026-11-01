"""Immutable, read-only meter preparation contracts; no activation token."""
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from application.household_storage import HouseholdMeterConfiguration
from core.households import HouseholdContext, HouseholdService
from core.metering import ChannelValue, MeasurementChannel
from core.metering_records import (
    MeteringComponentChoice,
    PreparationFacts,
    ServiceBinding,
    StreamSnapshot,
)
from core.service_presets import ServicePreset
from core.utility_configuration import ServiceType


@dataclass(frozen=True)
class MeterPreparation:
    action: str
    household_id: str
    stream_id: str
    meter_present: bool | None
    operation_month: str
    warning: str | None
    fields: tuple[MeasurementChannel, ...]
    baseline_source_month: str | None
    baseline_candidates: tuple[ChannelValue, ...]
    baseline_confirmation_required: bool
    expected_context: PreparationFacts
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class ValidatedMeterPreparation:
    form: MeterPreparation
    values: tuple[ChannelValue, ...]


@dataclass(frozen=True)
class MeterCommitResult:
    snapshot: StreamSnapshot
    activation_facts: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class MeteringChoice:
    key: str
    label: str


@dataclass(frozen=True)
class MeteringSource:
    stream_id: str
    channel_id: str
    label: str
    unit: str


@dataclass(frozen=True)
class MeteringStreamView:
    snapshot: StreamSnapshot
    label: str
    activated: bool
    first_month: str | None
    baseline_source: str | None


@dataclass(frozen=True)
class MeteringScreen:
    households: tuple[MeteringChoice, ...]
    household_id: str | None
    suppliers: tuple[MeteringChoice, ...]
    accounts: tuple[MeteringChoice, ...]
    services: tuple[MeteringChoice, ...]
    streams: tuple[MeteringStreamView, ...]
    context: HouseholdContext | None = None


@dataclass(frozen=True)
class MeteringBindingForm:
    household_id: str
    service_key: str
    title: str
    expected: ServiceBinding | None
    components: tuple[MeteringComponentChoice, ...]
    sources: tuple[MeteringSource, ...]
    accounts: tuple[MeteringChoice, ...]
    sources_pinned: bool
    context: HouseholdContext | None = None

    def submission(self, components: Mapping[int, tuple[str, str]],
                   payment_account: str | None, submission_account: str | None) -> "SubmitMeteringBinding":
        return SubmitMeteringBinding(self, MappingProxyType(dict(components)), payment_account, submission_account)


@dataclass(frozen=True)
class SubmitMeteringBinding:
    form: MeteringBindingForm
    components: Mapping[int, tuple[str, str]]
    payment_account: str | None
    submission_account: str | None

    def __post_init__(self):
        object.__setattr__(self, 'components', MappingProxyType(dict(self.components)))


@dataclass(frozen=True)
class SubmitMeteringPreparation:
    form: MeterPreparation
    values: Mapping[str, str]
    baseline_confirmed: bool = False

    def __post_init__(self):
        object.__setattr__(self, 'values', MappingProxyType(dict(self.values)))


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
