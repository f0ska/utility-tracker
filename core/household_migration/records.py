"""Immutable inputs, source facts, and outcomes for household migration."""
from dataclasses import dataclass
from typing import Literal

from core.utility_configuration import ProviderCutoff


class MigrationError(ValueError):
    """Malformed manifest or unsupported source evidence."""


@dataclass(frozen=True)
class HouseholdMapping:
    household_id: str
    name: str
    address: str | None


@dataclass(frozen=True)
class AccountMapping:
    source_account_key: str
    household_id: str
    account_id: str
    title: str
    supplier_account_id: str | None


@dataclass(frozen=True)
class ServiceMapping:
    source_service_key: str
    household_id: str
    service_id: str
    preset_key: str
    plan_id: str
    title: str
    cutover_active: bool
    submission_supplier_account_id: str | None
    component_map: tuple[tuple[str, str], ...]
    catalog_service_id: str | None = None
    provider_id: str | None = None
    cutover_method: str | None = None
    cutover_plan_id: str | None = None
    fixed_from_first_saved_month: bool = False


@dataclass(frozen=True)
class HistoricalEpisode:
    continuity_confirmed: bool
    baseline_kind: Literal['earliest_saved', 'manual', 'derived_saved_quantity']
    opening_month: str
    opening_values: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class StreamMapping:
    stream_id: str
    household_id: str
    mode: Literal['existing', 'new']
    channels: tuple[tuple[str, str], ...]
    meter_present: bool
    opening_values: tuple[tuple[str, str], ...]
    baseline_confirmed: bool
    historical_episode: HistoricalEpisode | None = None
    display_name: str | None = None


@dataclass(frozen=True)
class ProviderDeclaration:
    provider_id: str
    name: str


@dataclass(frozen=True)
class SupplierAccountDeclaration:
    supplier_account_id: str
    household_id: str
    provider_id: str
    account_number: str


@dataclass(frozen=True)
class CatalogServiceDeclaration:
    catalog_service_id: str
    title: str


@dataclass(frozen=True)
class ProviderServiceDeclaration:
    provider_id: str
    catalog_service_id: str


@dataclass(frozen=True)
class TariffDeclaration:
    plan_id: str
    provider_id: str
    catalog_service_id: str
    name: str
    source_service_keys: tuple[str, ...]
    fixed_rates: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class MigrationManifest:
    version: int
    migration_id: str
    source_digest: str
    cutover_month: str
    households: tuple[HouseholdMapping, ...]
    accounts: tuple[AccountMapping, ...]
    services: tuple[ServiceMapping, ...]
    streams: tuple[StreamMapping, ...]
    empty_period_household_id: str
    selected_household_id: str
    providers: tuple[ProviderDeclaration, ...] = ()
    supplier_accounts: tuple[SupplierAccountDeclaration, ...] = ()
    catalog_services: tuple[CatalogServiceDeclaration, ...] = ()
    provider_services: tuple[ProviderServiceDeclaration, ...] = ()
    tariffs: tuple[TariffDeclaration, ...] = ()


@dataclass(frozen=True)
class SchemaSignature:
    """PRAGMA column tuples, FK tuples, and normalized required index/guard SQL."""
    columns: tuple[tuple[str, str, int, str | None, int], ...]
    foreign_keys: tuple[tuple[object, ...], ...] = ()
    indexes: tuple[str, ...] = ()
    guards: tuple[str, ...] = ()
    table_definition: str = ''


@dataclass(frozen=True)
class TableInventory:
    name: str
    primary_key: tuple[str, ...]
    count: int
    digest: str
    schema: SchemaSignature


@dataclass(frozen=True)
class SourceComponent:
    component_id: str
    kind: str
    unit: str
    channel_id: str | None = None
    rates: tuple[tuple[str, str | None], ...] = ()
    title: str = ''


@dataclass(frozen=True)
class SourceChannel:
    channel_id: str
    role: str
    unit: str


@dataclass(frozen=True)
class SourceService:
    service_key: str
    account_key: str
    billing_mode: str
    catalog_mode: str
    components: tuple[SourceComponent, ...]
    channel_ids: tuple[str, ...] = ()
    saved_months: tuple[str, ...] = ()
    first_saved_charge_month: str | None = None


@dataclass(frozen=True)
class MigrationStreamSnapshot:
    stream_id: str
    household_id: str
    channels: tuple[SourceChannel, ...]
    saved_months: tuple[str, ...] = ()
    complete_continuation: bool = False
    meter_present: bool = True
    opening_months: tuple[str, ...] = ()


@dataclass(frozen=True)
class TargetIdentity:
    kind: str
    identity: str
    household_id: str
    text: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class SourceInventory:
    source_digest: str
    tables: tuple[TableInventory, ...]
    supported_schema: tuple[tuple[str, SchemaSignature], ...]
    normalized_version: int
    normalized_authoritative: bool
    metering_version: int
    household_version: int
    services: tuple[SourceService, ...] = ()
    channels: tuple[SourceChannel, ...] = ()
    financial_account_keys: tuple[str, ...] = ()
    streams: tuple[MigrationStreamSnapshot, ...] = ()
    target_identities: tuple[TargetIdentity, ...] = ()
    prior_month_candidates: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    nonempty_destination_households: tuple[str, ...] = ()
    provenance_errors: tuple[str, ...] = ()
    endpoints: tuple['SavedEndpoint', ...] = ()
    saved_lines: tuple['SavedMeteredLine', ...] = ()
    real_episode_channels: tuple[str, ...] = ()
    archived_households: tuple[str, ...] = ()
    provider_cutoffs: tuple[ProviderCutoff, ...] = ()


@dataclass(frozen=True)
class Diagnostic:
    code: str
    location: str
    message: str


@dataclass(frozen=True)
class FamilyAccounting:
    family: str
    source_count: int
    source_digest: str
    disposition: str
    target_count: int = 0
    retained_count: int = 0
    unexplained_count: int = 0


@dataclass(frozen=True)
class MigrationPreview:
    source_digest: str
    mapping_digest: str
    inventory: tuple[FamilyAccounting, ...]
    diagnostics: tuple[Diagnostic, ...]
    semantic_oracle: str
    planned_identities: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class MigrationResult:
    migration_id: str
    source_digest: str
    mapping_digest: str
    inventory: tuple[FamilyAccounting, ...]
    identity_count: int
    completed: bool


@dataclass(frozen=True)
class SavedEndpoint:
    channel_id: str
    month: str
    value: str
    source_pk: tuple[str, ...]


@dataclass(frozen=True)
class SavedMeteredLine:
    channel_id: str | None
    component_id: str | None
    service_key: str
    component_key: str
    catalog_kind: str | None
    catalog_unit: str | None
    charge_kind: str
    unit: str
    month: str
    quantity: str | None
    interval_start: str | None
    interval_end: str | None
    source_pk: tuple[str, ...]


@dataclass(frozen=True)
class HistoricalImport:
    opening_month: str
    openings: tuple[tuple[str, str], ...]
    endpoints: tuple[SavedEndpoint, ...]
    evidence: tuple[tuple[str, str, str, tuple[tuple[str, str], ...], tuple[tuple[str, ...], ...]], ...] = ()
