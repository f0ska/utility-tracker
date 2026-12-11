"""Immutable metering values and storage errors shared across boundaries."""
from dataclasses import dataclass

from core.metering import MeasurementStream, MeterEpisode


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
class StreamSnapshot:
    stream: MeasurementStream
    episodes: tuple[MeterEpisode, ...]
    revision: int
