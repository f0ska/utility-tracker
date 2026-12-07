"""Immutable metering values and storage errors shared across boundaries."""
from dataclasses import dataclass

from core.billing import BillCalculation
from core.catalog import MeterChannelDefinition, UtilityDefinition
from core.metering import MeasurementStream, MeterEpisode, MonthlyConsumption
from core.period_workflow import NamedValue, UtilityPeriodInput


class MeteringStorageError(ValueError):
    """Invalid storage input or inconsistent persisted metering state."""


class MeteringConflictError(ValueError):
    """The caller's expected state is stale or a command was replayed."""


class MeteringUnknownIdentityError(MeteringStorageError):
    """A requested metering identity does not exist."""


@dataclass(frozen=True)
class Household:
    household_id: str
    name: str
    address: str | None = None


@dataclass(frozen=True)
class HouseholdManagementRow(Household):
    archived: bool = False


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str
    revision: int = 0
    archived: bool = False


@dataclass(frozen=True)
class SupplierAccount:
    supplier_account_id: str
    household_id: str
    supplier_id: str
    account_number: str


@dataclass(frozen=True)
class ComponentBinding:
    component_id: int
    stream_id: str
    channel_id: str


@dataclass(frozen=True)
class ServiceBinding:
    household_id: str
    service_key: str
    payment_supplier_account_id: str | None
    submission_supplier_account_id: str | None
    components: tuple[ComponentBinding, ...]


@dataclass(frozen=True)
class StreamSnapshot:
    stream: MeasurementStream
    episodes: tuple[MeterEpisode, ...]
    revision: int


@dataclass(frozen=True)
class MeteringComponentChoice:
    component_id: int
    key: str
    title: str
    channel_key: str
    measurement_unit: str


@dataclass(frozen=True)
class MeteringServiceChoice:
    service_key: str
    title: str
    channels: tuple[MeterChannelDefinition, ...]
    components: tuple[MeteringComponentChoice, ...]
    preset_key: str | None = None
    preset_version: int | None = None


@dataclass(frozen=True)
class MeteredServiceCalculation:
    """Read-only preview with current catalog and exact measurement provenance."""

    household_id: str
    month: str
    definition: UtilityDefinition
    period_input: UtilityPeriodInput
    binding: ServiceBinding
    streams: tuple[StreamSnapshot, ...]
    consumptions: tuple[MonthlyConsumption, ...]
    metered_quantities: tuple[NamedValue, ...]
    calculation: BillCalculation | None


@dataclass(frozen=True)
class PreparationMapping:
    service_key: str
    component_id: int
    legacy_channel_id: int
    stream_id: str
    channel_id: str
    account_key: str


@dataclass(frozen=True)
class PreparationFacts:
    calendar_month: str
    previous_month: str
    snapshot: StreamSnapshot
    bindings: tuple[ServiceBinding, ...]
    catalog: tuple[tuple[object, ...], ...]
    mappings: tuple[PreparationMapping, ...]
    previous_period_exists: bool
    legacy_readings: tuple[tuple[str, int, str], ...]
    payments: tuple[tuple[int, str, str], ...]
    activation_facts: tuple[tuple[object, ...], ...] = ()
