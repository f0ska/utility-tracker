"""Immutable, read-only meter preparation contracts; no activation token."""
from dataclasses import dataclass

from adapters.sqlite_metering import PreparationFacts, StreamSnapshot
from core.metering import ChannelValue, MeasurementChannel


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


@dataclass(frozen=True)
class ValidatedMeterPreparation:
    form: MeterPreparation
    values: tuple[ChannelValue, ...]


@dataclass(frozen=True)
class MeterCommitResult:
    snapshot: StreamSnapshot
    activation_facts: tuple[tuple[object, ...], ...]
