"""Immutable, persistence-free contract for the supported household transfer."""
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal, cast

from core.households import validate_month
from core.service_presets import BUILT_IN_PRESETS
from core.utility_configuration import ProviderCutoff, effective_provider_cutoff


class MigrationError(ValueError):
    """Malformed manifest or unsupported source evidence."""


HOUSEHOLD_ARCHIVE_TABLE = 'household_archive_status'


SOURCE_FAMILIES = (
    'readings', 'tariffs', 'accounts', 'schema_migrations', 'normalized_state',
    'utility_services', 'meter_channels', 'tariff_components', 'tariff_rates',
    'quantity_defaults', 'periods', 'meter_readings', 'charge_quantities',
    'charges', 'charge_lines', 'account_payments', 'account_balance_adjustments',
    'account_payment_reversals', 'account_balance_adjustment_reversals',
    'charge_skips', 'charge_skip_reversals',
    'metering_households', 'metering_suppliers', 'metering_supplier_accounts',
    'metering_streams', 'metering_channels', 'metering_episodes',
    'metering_episode_values', 'metering_reading_months', 'metering_service_bindings',
    'metering_component_bindings', 'metering_activations', 'metering_legacy_channels',
    'metering_active_services', 'metering_charge_provenance', 'metering_schema_versions',
    'household_schema_versions', 'metering_write_scope', 'household_write_scope',
)
TARGET_FAMILIES = tuple('household_' + name for name in (
    'services', 'accounts', 'plans', 'plan_components', 'plan_rates', 'assignments',
    'activity', 'component_bindings', 'quantity_defaults', 'periods', 'charges',
    'charge_lines', 'charge_inputs', 'charge_provenance', 'payments', 'adjustments',
    'skips', 'payment_reversals', 'adjustment_reversals', 'skip_reversals', 'workspace_state', 'stream_collection',
))
MIGRATION_FAMILIES = tuple('household_migration_' + name for name in (
    'runs', 'source_rows', 'keys', 'households', 'streams', 'charge_facts'))

UTILITY_CONFIGURATION_FAMILIES = (
    'utility_configuration_schema_versions', 'utility_catalog_services', 'utility_provider_services', 'utility_service_types',
    'utility_provider_offerings', 'utility_plan_metadata', 'utility_plan_roles',
    'utility_connections', 'utility_agreements', 'utility_assignment_metadata',
    'utility_activity_metadata', 'utility_account_metadata', 'utility_meter_metadata',
    'utility_meter_capabilities', 'utility_measurement_bindings', 'utility_source_terms',
    'utility_compatibility_issues',
)

PROVIDER_AVAILABILITY_FAMILIES = ('utility_provider_cutoffs', 'utility_provider_service_cutoffs')

METADATA_FAMILIES = ('schema_migrations', 'normalized_state', 'metering_schema_versions',
                     'household_schema_versions', 'metering_write_scope', 'household_write_scope')
COPIED_FAMILIES = ('utility_services', 'tariff_components', 'tariff_rates', 'quantity_defaults',
                  'periods', 'charges', 'charge_lines', 'charge_quantities', 'account_payments',
                  'account_balance_adjustments', 'account_payment_reversals',
                  'account_balance_adjustment_reversals', 'charge_skips', 'charge_skip_reversals')


def family_disposition(name: str) -> str:
    if name in UTILITY_CONFIGURATION_FAMILIES or name in PROVIDER_AVAILABILITY_FAMILIES:
        return 'validate-existing-configuration'
    if name in METADATA_FAMILIES or name in MIGRATION_FAMILIES:
        return 'metadata'
    if name in COPIED_FAMILIES:
        return 'copy-compatible-and-retain-source'
    if name in SOURCE_FAMILIES:
        return 'retain-source'
    if name in TARGET_FAMILIES:
        return 'validate-existing-target'
    raise MigrationError(f'Unknown source family: {name}')


def canonical_value(value: object) -> object:
    """Typed serialization preserves NULL, integer/float distinction and Decimal scale."""
    if value is None:
        return ['null']
    if isinstance(value, bool):
        return ['bool', value]
    if isinstance(value, int):
        return ['int', str(value)]
    if isinstance(value, float):
        if not Decimal(str(value)).is_finite():
            raise MigrationError('Nonfinite source float')
        return ['float', value.hex()]
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise MigrationError('Nonfinite source Decimal')
        return ['decimal', str(value)]
    if isinstance(value, str):
        return ['text', value]
    if isinstance(value, bytes):
        return ['blob', value.hex()]
    if isinstance(value, (tuple, list)):
        return ['sequence', [canonical_value(item) for item in value]]
    raise MigrationError(f'Unsupported canonical value type: {type(value).__name__}')


def canonical_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(canonical_value(value), ensure_ascii=False,
                                    separators=(',', ':')).encode()).hexdigest()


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


def _text(value: object, field: str, nullable: bool = False, empty: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise MigrationError(f'{field}: expected {"nullable " if nullable else ""}text')
    return value


def _pairs(value: object, field: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict):
        raise MigrationError(f'{field}: expected object')
    result = []
    for key, item in value.items():
        _text(key, field)
        _text(item, field)
        result.append((key, item))
    return tuple(sorted(result))


def _object(value: object, keys: set[str], field: str) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise MigrationError(f'{field}: expected exact fields {sorted(keys)}')
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise MigrationError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def parse_manifest(raw: str | dict) -> MigrationManifest:
    """Validate versioned JSON syntax and scalar types; no database access."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, TypeError) as error:
            raise MigrationError(str(error)) from error
    fields = set(MigrationManifest.__dataclass_fields__)
    extra_fields = {'providers', 'supplier_accounts', 'catalog_services', 'provider_services', 'tariffs'}
    if isinstance(raw, dict) and raw.get('version') in (1, 2):
        fields -= extra_fields
    data = _object(raw, fields, 'manifest')
    if type(data['version']) is not int or data['version'] not in (1, 2, 3):
        raise MigrationError('Unsupported manifest version')
    for key in ('migration_id', 'source_digest', 'cutover_month', 'empty_period_household_id', 'selected_household_id'):
        _text(data[key], key)
    if not re.fullmatch('[0-9a-fA-F]{64}', data['source_digest']):
        raise MigrationError('source_digest: expected SHA-256 text')
    validate_month(data['cutover_month'])
    records = {}
    for field, cls in (('households', HouseholdMapping), ('accounts', AccountMapping),
                       ('services', ServiceMapping), ('streams', StreamMapping)):
        if not isinstance(data[field], list):
            raise MigrationError(f'{field}: expected array')
        items = []
        for value in data[field]:
            keys = set(cls.__dataclass_fields__)
            if cls is ServiceMapping:
                if data['version'] < 3:
                    keys -= {'catalog_service_id', 'provider_id', 'cutover_method', 'cutover_plan_id'}
                if data['version'] < 3 or not isinstance(value, dict) or 'fixed_from_first_saved_month' not in value:
                    keys.remove('fixed_from_first_saved_month')
            if cls is StreamMapping:
                keys.remove('historical_episode')
                if data['version'] < 3:
                    keys.remove('display_name')
                if data['version'] >= 2 and isinstance(value, dict) and 'historical_episode' in value:
                    keys.add('historical_episode')
            row = dict(_object(value, keys, field))
            for key, item in row.items():
                if key == 'historical_episode':
                    if item is not None:
                        episode = dict(_object(item, set(HistoricalEpisode.__dataclass_fields__), key))
                        if episode['continuity_confirmed'] is not True:
                            raise MigrationError('Historical continuity must be explicitly confirmed')
                        if episode['baseline_kind'] not in ('earliest_saved', 'manual', 'derived_saved_quantity'):
                            raise MigrationError('Unsupported historical baseline')
                        validate_month(episode['opening_month'])
                        episode['opening_values'] = _pairs(episode['opening_values'], key)
                        for _, text in episode['opening_values']:
                            _opening_number(text)
                        if episode['baseline_kind'] == 'derived_saved_quantity' and episode['opening_values']:
                            raise MigrationError('Derived baseline requires empty operator openings')
                        row[key] = HistoricalEpisode(**episode)
                elif key == 'fixed_from_first_saved_month':
                    if item is not True:
                        raise MigrationError(f'{field}.{key}: expected literal true')
                elif key in ('cutover_active', 'meter_present', 'baseline_confirmed'):
                    if type(item) is not bool:
                        raise MigrationError(f'{field}.{key}: expected boolean')
                elif key in ('channels', 'component_map', 'opening_values'):
                    row[key] = _pairs(item, key)
                else:
                    _text(item, key, nullable=key in ('address', 'supplier_account_id', 'submission_supplier_account_id', 'cutover_plan_id'),
                          empty=key == 'address' or (key == 'title' and cls is AccountMapping))
            if cls is StreamMapping:
                if row['mode'] not in ('existing', 'new'):
                    raise MigrationError('Unsupported stream mode')
                for _, text in row['opening_values']:
                    try:
                        number = Decimal(text)
                    except InvalidOperation as error:
                        raise MigrationError('Invalid opening Decimal text') from error
                    if not number.is_finite() or number < 0:
                        raise MigrationError('Opening values must be finite and nonnegative')
            items.append(cls(**row))
        records[field] = tuple(items)
    if data['version'] == 3:
        for field, cls in (('providers', ProviderDeclaration), ('supplier_accounts', SupplierAccountDeclaration),
                           ('catalog_services', CatalogServiceDeclaration), ('provider_services', ProviderServiceDeclaration),
                           ('tariffs', TariffDeclaration)):
            if not isinstance(data[field], list):
                raise MigrationError(f'{field}: expected array')
            items = []
            for value in data[field]:
                row = dict(_object(value, set(cls.__dataclass_fields__), field))
                for key, item in row.items():
                    if key == 'source_service_keys':
                        if not isinstance(item, list):
                            raise MigrationError('source_service_keys: expected unique array')
                        for source_key in item:
                            _text(source_key, key)
                        if len(item) != len(set(item)):
                            raise MigrationError('source_service_keys: expected unique array')
                        row[key] = tuple(item)
                    elif key == 'fixed_rates':
                        row[key] = _pairs(item, key)
                        for effective, amount in row[key]:
                            try:
                                if date.fromisoformat(effective).isoformat() != effective or not Decimal(amount).is_finite() or Decimal(amount) < 0:
                                    raise ValueError
                            except (ValueError, InvalidOperation) as error:
                                raise MigrationError('fixed_rates: expected dates and nonnegative finite amounts') from error
                    else:
                        _text(item, key, empty=key == 'account_number')
                items.append(cls(**row))
            records[field] = tuple(items)
    return MigrationManifest(**{**data, **records})


def serialize_manifest(manifest: MigrationManifest) -> str:
    data = asdict(manifest)
    if manifest.version < 3:
        for field in ('providers', 'supplier_accounts', 'catalog_services', 'provider_services', 'tariffs'):
            data.pop(field)
    for row in data['services']:
        row['component_map'] = dict(row['component_map'])
        if manifest.version < 3 or not row['fixed_from_first_saved_month']:
            row.pop('fixed_from_first_saved_month')
        if manifest.version < 3:
            for field in ('catalog_service_id', 'provider_id', 'cutover_method', 'cutover_plan_id'):
                row.pop(field)
    for row in data.get('tariffs', []):
        row['fixed_rates'] = dict(row['fixed_rates'])
    for row in data['streams']:
        for field in ('channels', 'opening_values'):
            row[field] = dict(row[field])
        if manifest.version < 3:
            row.pop('display_name')
        if manifest.version == 1:
            row.pop('historical_episode')
        elif row['historical_episode'] is not None:
            row['historical_episode']['opening_values'] = dict(row['historical_episode']['opening_values'])
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def mapping_digest(manifest: MigrationManifest) -> str:
    return hashlib.sha256(serialize_manifest(manifest).encode()).hexdigest()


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


def _schema_equal(left: SchemaSignature, right: SchemaSignature) -> bool:
    def normalize(sql: str) -> str:
        return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|\s+", lambda match: ' ' if match.group().isspace() else match.group(), sql).strip()
    return (normalize(left.table_definition) == normalize(right.table_definition)
            and left.columns == right.columns and set(left.foreign_keys) == set(right.foreign_keys)
            and {normalize(s) for s in left.indexes} == {normalize(s) for s in right.indexes}
            and {normalize(s) for s in left.guards} == {normalize(s) for s in right.guards})


def validate_manifest(manifest: MigrationManifest, source: SourceInventory) -> tuple[Diagnostic, ...]:
    """Return all exact diagnostics from immutable, complete caller evidence."""
    errors: list[Diagnostic] = []

    def reject(code: str, location: str, message: str):
        errors.append(Diagnostic(code, location, message))

    if source.source_digest != manifest.source_digest:
        reject('stale-source', 'source_digest', 'Source content differs from manifest')
    if (source.normalized_version, source.metering_version, source.household_version) != (21, 2, 2):
        reject('unsupported-version', 'versions', 'Requires normalized21/metering2/household2')
    if source.normalized_authoritative is not True:
        reject('non-authoritative', 'normalized_state', 'Normalized authority is required')
    schemas = dict(source.supported_schema)
    tables = {table.name: table for table in source.tables}
    required = set(SOURCE_FAMILIES) | set(TARGET_FAMILIES) | set(UTILITY_CONFIGURATION_FAMILIES)
    cutoff_families = set(PROVIDER_AVAILABILITY_FAMILIES) & tables.keys()
    if cutoff_families:
        required.update(PROVIDER_AVAILABILITY_FAMILIES)
    recognized = required | set(MIGRATION_FAMILIES) | {HOUSEHOLD_ARCHIVE_TABLE}
    for name in sorted(required - set(schemas)):
        reject('missing-supported-schema', name, 'Supported fixture signature missing')
    for name in sorted(required - set(tables)):
        reject('missing-family', name, 'Required source/target table missing')
    for table in source.tables:
        if table.name not in recognized:
            reject('unknown-family', table.name, 'Unclassified user table')
        elif table.name == HOUSEHOLD_ARCHIVE_TABLE and table.name not in schemas:
            reject('missing-supported-schema', table.name, 'Supported fixture signature missing')
        elif table.name in schemas and not _schema_equal(table.schema, schemas[table.name]):
            reject('schema-mismatch', table.name, 'Columns, FKs, indexes or guards differ')
        if table.count < 0 or not re.fullmatch('[0-9a-fA-F]{64}', table.digest):
            reject('invalid-inventory', table.name, 'Invalid count or SHA-256 digest')
        expected_pk = tuple(c[0] for c in sorted(table.schema.columns, key=lambda c: c[4]) if c[4])
        if table.primary_key != expected_pk:
            reject('primary-key-mismatch', table.name, 'Stable primary key differs from schema')
        if table.name in ('metering_write_scope', 'household_write_scope') and table.count:
            reject('active-write-scope', table.name, 'Write scopes must be empty')
    extension_version = tables.get('utility_configuration_schema_versions')
    if extension_version is not None and (extension_version.count != 1 or extension_version.digest != canonical_digest(((2,),))):
        reject('unsupported-version', 'utility_configuration_schema_versions', 'Requires exactly utility configuration version 2')
    if len(tables) != len(source.tables) or len(schemas) != len(source.supported_schema):
        reject('duplicate-evidence', 'tables', 'Duplicate table/schema evidence')

    def unique(rows, attribute: str, label: str):
        values = [getattr(row, attribute) for row in rows]
        if len(values) != len(set(values)):
            reject('duplicate-mapping', label, f'Duplicate {attribute}')

    for rows, attr, label in ((manifest.households, 'household_id', 'households'),
                              (manifest.accounts, 'source_account_key', 'accounts'),
                              (manifest.accounts, 'account_id', 'accounts'),
                              (manifest.services, 'source_service_key', 'services'),
                              (manifest.services, 'service_id', 'services'),
                              (manifest.streams, 'stream_id', 'streams')):
        unique(rows, attr, label)
    if manifest.version < 3:
        unique(manifest.services, 'plan_id', 'services')
    else:
        for rows, attr, label in ((manifest.providers, 'provider_id', 'providers'),
                                  (manifest.supplier_accounts, 'supplier_account_id', 'supplier_accounts'),
                                  (manifest.catalog_services, 'catalog_service_id', 'catalog_services'),
                                  (manifest.tariffs, 'plan_id', 'tariffs')):
            unique(rows, attr, label)
        memberships = [(row.provider_id, row.catalog_service_id) for row in manifest.provider_services]
        if len(memberships) != len(set(memberships)):
            reject('duplicate-mapping', 'provider_services', 'Duplicate provider/service pair')
        providers = {row.provider_id for row in manifest.providers}
        catalog = {row.catalog_service_id for row in manifest.catalog_services}
        supplier_accounts = {row.supplier_account_id: row for row in manifest.supplier_accounts}
        tariffs = {row.plan_id: row for row in manifest.tariffs}
        mapped_households = {row.household_id for row in manifest.households}
        for account in manifest.supplier_accounts:
            if account.provider_id not in providers or account.household_id not in mapped_households:
                reject('supplier-account-reference', account.supplier_account_id, 'Unknown provider or household')
        for account in manifest.accounts:
            declared = supplier_accounts.get(account.supplier_account_id) if account.supplier_account_id is not None else None
            if declared is None or declared.household_id != account.household_id:
                reject('supplier-account-reference', account.account_id, 'Financial account requires a declared same-household personal account')
        for provider, service in memberships:
            if provider not in providers or service not in catalog:
                reject('provider-service-reference', service, 'Unknown provider or catalogue service')
        for tariff in manifest.tariffs:
            if (tariff.provider_id, tariff.catalog_service_id) not in memberships:
                reject('tariff-reference', tariff.plan_id, 'Missing provider/service membership')
            if bool(tariff.source_service_keys) == bool(tariff.fixed_rates):
                reject('tariff-source', tariff.plan_id, 'Declare source mappings or an explicit fixed schedule')
        for service in manifest.services:
            source_service = next((row for row in source.services if row.service_key == service.source_service_key), None)
            if (service.provider_id, service.catalog_service_id) not in memberships:
                reject('service-reference', service.service_id, 'Missing provider/service membership')
            historical = tariffs.get(service.plan_id)
            if historical is None or (historical.provider_id, historical.catalog_service_id) != (service.provider_id, service.catalog_service_id) or service.source_service_key not in historical.source_service_keys:
                reject('tariff-reference', service.service_id, 'Historical tariff declaration does not match service')
            cutover = tariffs.get(service.cutover_plan_id) if service.cutover_plan_id is not None else None
            if service.cutover_method not in ('metered', 'fixed', 'monthly_amount'):
                reject('cutover-method', service.service_id, 'Expected metered, fixed, or monthly_amount')
            elif service.cutover_method == 'monthly_amount':
                if service.cutover_plan_id is not None:
                    reject('cutover-plan', service.service_id, 'Monthly amount must not select a tariff')
            elif cutover is None or (cutover.provider_id, cutover.catalog_service_id) != (service.provider_id, service.catalog_service_id):
                reject('cutover-plan', service.service_id, 'Cutover tariff must match provider and catalogue service')
            elif service.cutover_method == 'fixed':
                if source_service and any(c.kind == 'quantity' for c in source_service.components) and not cutover.fixed_rates:
                    reject('cutover-plan', service.service_id, 'Quantity replacement requires an explicit fixed schedule')
                if cutover.fixed_rates and cutover.fixed_rates[0][0] > manifest.cutover_month + '-01':
                    reject('cutover-plan', service.service_id, 'Fixed schedule must start by cutover')
            if service.fixed_from_first_saved_month:
                if (source_service is None or {c.kind for c in source_service.components} != {'quantity'}
                        or service.cutover_method != 'fixed' or cutover is None or not cutover.fixed_rates):
                    reject('cutover-plan', service.service_id, 'Historical fixed assignment requires a quantity-only source and an explicit fixed cutover schedule')
                else:
                    first_month = source_service.first_saved_charge_month or manifest.cutover_month
                    if cutover.fixed_rates[0][0] > first_month + '-01':
                        reject('cutover-plan', service.service_id, 'Fixed schedule must start by the first saved charge month, or by cutover when there are no saved charges')
            if cutover is not None and service.cutover_method in ('fixed', 'metered'):
                if cutover.fixed_rates:
                    kinds = {'fixed'}
                else:
                    mapped_source = next((row for row in source.services if row.service_key in cutover.source_service_keys), None)
                    kinds = {component.kind for component in mapped_source.components} if mapped_source else set()
                valid = kinds == {'fixed'} if service.cutover_method == 'fixed' else 'metered' in kinds and kinds <= {'metered', 'fixed'}
                if not valid:
                    reject('cutover-plan', service.service_id, 'Cutover tariff components do not match billing method')
            account = next((row for row in manifest.accounts if source_service is not None and row.source_account_key == source_service.account_key), None)
            if account is not None:
                declared = supplier_accounts.get(account.supplier_account_id) if account.supplier_account_id is not None else None
                if declared is None or (declared.household_id, declared.provider_id) != (service.household_id, service.provider_id):
                    reject('supplier-account-reference', service.service_id, 'Payment account must match household and provider')
            if service.submission_supplier_account_id is not None:
                declared = supplier_accounts.get(service.submission_supplier_account_id)
                if declared is None or declared.household_id != service.household_id:
                    reject('supplier-account-reference', service.service_id, 'Submission account must match household')
    households = {h.household_id: h for h in manifest.households}
    for key in (manifest.selected_household_id, manifest.empty_period_household_id):
        if key not in households:
            reject('unknown-household', key, 'Selection/empty periods require a mapped household')
    accounts = {a.source_account_key: a for a in manifest.accounts}
    services = {s.service_key: s for s in source.services}
    expected_accounts = set(source.financial_account_keys) | {s.account_key for s in source.services}
    if set(accounts) != expected_accounts:
        reject('account-coverage', 'accounts', f'Expected exact keys {sorted(expected_accounts)}')
    if {s.source_service_key for s in manifest.services} != set(services):
        reject('service-coverage', 'services', f'Expected exact keys {sorted(services)}')
    for row in (*manifest.accounts, *manifest.services, *manifest.streams):
        if row.household_id not in households:
            reject('unknown-household', row.household_id, 'Mapped identity has no household')
    providers = {identity.identity for identity in source.target_identities if identity.kind == 'provider'}
    memberships = {(identity.identity, identity.text[0]) for identity in source.target_identities
                   if identity.kind == 'provider_service'}
    cutoff_keys = set()
    for cutoff in source.provider_cutoffs:
        key = (cutoff.provider_id, cutoff.catalog_service_id)
        if key in cutoff_keys or cutoff.provider_id not in providers or (
            cutoff.catalog_service_id is not None and key not in memberships
        ):
            reject('invalid-provider-cutoff', cutoff.provider_id, 'Cutoff identity is missing or duplicated')
        cutoff_keys.add(key)
    whole, offerings = PROVIDER_AVAILABILITY_FAMILIES
    cutoff_rows = (
        (whole, tuple(sorted((c.provider_id, c.cutoff_month)
                             for c in source.provider_cutoffs if c.catalog_service_id is None))),
        (offerings, tuple(sorted((c.provider_id, c.catalog_service_id, c.cutoff_month)
                                 for c in source.provider_cutoffs if c.catalog_service_id is not None))),
    )
    for family, rows in cutoff_rows:
        table = tables.get(family)
        if ((table is None and rows) or (table is not None and
                (table.count != len(rows) or table.digest != canonical_digest(rows)))):
            reject('provider-cutoff-evidence-mismatch', family, 'Cutoff records differ from table inventory')
    if manifest.version == 3:
        for service in manifest.services:
            if service.provider_id is not None and service.catalog_service_id is not None:
                cutoff = effective_provider_cutoff(source.provider_cutoffs, service.provider_id, service.catalog_service_id)
                if cutoff is not None and manifest.cutover_month >= cutoff:
                    reject('closed-provider-service', service.service_id, f'Provider service unavailable from {cutoff}')
    for identity in source.target_identities:
        if identity.kind == 'household' and identity.identity in households:
            row = households[identity.identity]
            if identity.text != (row.name, row.address):
                reject('identity-mismatch', row.household_id, 'Existing household text differs')
        for rows, kind, attr in ((manifest.accounts, 'account', 'account_id'),
                                 (manifest.services, 'service', 'service_id'),
                                 (manifest.services, 'plan', 'plan_id')):
            if manifest.version == 3 and kind == 'plan':
                continue
            if identity.kind == kind and any(getattr(r, attr) == identity.identity for r in rows):
                reject('target-collision', identity.identity, 'Destination identity already exists')
        if manifest.version == 3:
            if identity.kind == 'provider':
                declaration = next((r for r in manifest.providers if r.provider_id == identity.identity), None)
                if declaration is not None and identity.text != (declaration.name,):
                    reject('identity-mismatch', identity.identity, 'Existing provider differs from declaration')
            elif identity.kind == 'supplier_account':
                declaration = next((r for r in manifest.supplier_accounts if r.supplier_account_id == identity.identity), None)
                if declaration is not None and (identity.household_id != declaration.household_id or identity.text != (declaration.provider_id, declaration.account_number)):
                    reject('identity-mismatch', identity.identity, 'Existing personal account differs from declaration')
            elif identity.kind == 'catalog_service':
                declaration = next((r for r in manifest.catalog_services if r.catalog_service_id == identity.identity), None)
                if declaration is not None and identity.text != (declaration.title, '0'):
                    reject('identity-mismatch', identity.identity, 'Existing catalogue service differs or is archived')
            elif identity.kind == 'provider_service':
                if (identity.identity, identity.text[0]) in {(r.provider_id, r.catalog_service_id) for r in manifest.provider_services} and identity.text[1] != '1':
                    reject('identity-mismatch', identity.identity, 'Existing provider/service membership is inactive')
            elif identity.kind == 'meter_metadata':
                declaration = next((r for r in manifest.streams if r.stream_id == identity.identity), None)
                placeholder = identity.text == ('', 'legacy')
                if declaration is not None and (identity.household_id != declaration.household_id or (identity.text[0] != declaration.display_name and not placeholder)):
                    reject('identity-mismatch', identity.identity, 'Existing meter metadata differs from declaration')
            elif identity.kind == 'meter_capability':
                declaration = next((r for r in manifest.streams if r.stream_id == identity.identity), None)
                if declaration is not None:
                    source_channels = {c.channel_id: c for c in source.channels}
                    expected = {target: source_channels[legacy].unit for legacy, target in declaration.channels if legacy in source_channels}
                    if expected.get(cast(str, identity.text[0])) != identity.text[1]:
                        reject('identity-mismatch', identity.identity, 'Existing meter capability differs from declaration')
            elif identity.kind == 'plan':
                declaration = next((r for r in manifest.tariffs if r.plan_id == identity.identity), None)
                if declaration is not None:
                    try:
                        actual = json.loads(identity.text[0] or '')
                        if declaration.fixed_rates:
                            components = [('recurring', declaration.name, 'fixed', '', None, None, declaration.fixed_rates)]
                            roles = []
                        else:
                            mapping = next(r for r in manifest.services if r.source_service_key == declaration.source_service_keys[0])
                            original = next(r for r in source.services if r.service_key == mapping.source_service_key)
                            preset = BUILT_IN_PRESETS.get(mapping.preset_key)
                            keys = dict(mapping.component_map)
                            role_by_key = {c.key: c.channel_key for c in preset.components}
                            unit_by_role = {c.key: c.unit for c in preset.channels}
                            components = [(keys[c.component_id], c.title, c.kind, c.unit, role_by_key[keys[c.component_id]], unit_by_role.get(cast(str, role_by_key[keys[c.component_id]])), c.rates) for c in original.components]
                            roles = sorted((c.key, c.title, c.unit) for c in preset.channels)
                        def component_signature(rows):
                            return sorted((row[0], row[1], row[2], row[3], row[4], row[5], tuple((day, None if amount is None else Decimal(amount)) for day, amount in row[6])) for row in rows)
                        expected_head = [declaration.name, declaration.provider_id, declaration.provider_id, declaration.catalog_service_id]
                        if actual[:4] != expected_head or component_signature(actual[4]) != component_signature(components) or [tuple(r) for r in actual[5]] != roles:
                            raise ValueError('different tariff')
                    except (ValueError, KeyError, IndexError, StopIteration, TypeError, InvalidOperation):
                        reject('identity-mismatch', identity.identity, 'Existing tariff differs from declaration and mapped structure')
    for household in source.archived_households:
        if household in households:
            reject('archived-destination', household, 'Destination household is archived')
    for household in source.nonempty_destination_households:
        if household in households:
            reject('nonempty-destination', household, 'Destination has service/financial history')
    for row in (*manifest.accounts, *manifest.services):
        supplier_id = (row.supplier_account_id if isinstance(row, AccountMapping)
                       else row.submission_supplier_account_id)
        if supplier_id is not None:
            if manifest.version == 3:
                matches = any(a.supplier_account_id == supplier_id and a.household_id == row.household_id
                              for a in manifest.supplier_accounts)
            else:
                matches = any(i.kind == 'supplier_account' and i.identity == supplier_id
                              and i.household_id == row.household_id for i in source.target_identities)
            if not matches:
                reject('supplier-account', supplier_id, 'Expected explicit same-household supplier account')
    channels = {c.channel_id: c for c in source.channels}
    required_channels: dict[str, str] = {}
    for mapped in manifest.services:
        service = services.get(mapped.source_service_key)
        if service is None:
            continue
        account = accounts.get(service.account_key)
        if account and account.household_id != mapped.household_id:
            reject('account-split', mapped.source_service_key, 'Shared account services must stay together')
        try:
            preset = BUILT_IN_PRESETS.get(mapped.preset_key)
        except ValueError:
            reject('unsupported-preset', mapped.source_service_key, mapped.preset_key)
            continue
        if (service.billing_mode, service.catalog_mode) != (preset.billing_mode, preset.catalog_mode):
            reject('incompatible-preset', mapped.source_service_key, 'Billing/catalog mode differs')
        mapping = dict(mapped.component_map)
        expected = {c.component_id for c in service.components}
        if set(mapping) != expected or len(set(mapping.values())) != len(mapping) or set(mapping.values()) != {c.key for c in preset.components}:
            reject('component-coverage', mapped.source_service_key, 'Component mapping is not a complete bijection')
        definitions = {c.key: c for c in preset.components}
        preset_channels = {c.key: c for c in preset.channels}
        for component in service.components:
            target = definitions.get(mapping.get(component.component_id, ''))
            if target is None:
                continue
            if (component.kind, component.unit) != (target.charge_kind, target.unit):
                reject('incompatible-component', component.component_id, 'Component kind/unit differs')
            if target.channel_key is not None:
                channel = channels.get(component.channel_id or '')
                role = preset_channels[target.channel_key]
                if channel is None or (channel.role, channel.unit) != (role.key, role.unit):
                    reject('incompatible-channel', component.component_id, 'Channel role/unit differs')
                elif channel.channel_id in required_channels and required_channels[channel.channel_id] != mapped.household_id:
                    reject('shared-channel-household', channel.channel_id, 'Shared source channel spans households')
                else:
                    required_channels[channel.channel_id] = mapped.household_id
        for month in service.saved_months:
            validate_month(month)
            if month >= manifest.cutover_month:
                reject('cutover-boundary', mapped.source_service_key, f'Saved month {month} is not before cutover')
    if manifest.version == 3:
        mapped_services = {row.source_service_key: row for row in manifest.services}
        for tariff in manifest.tariffs:
            users = {row.source_service_key for row in manifest.services if row.plan_id == tariff.plan_id}
            if set(tariff.source_service_keys) != users:
                reject('tariff-coverage', tariff.plan_id, 'Tariff source keys must exactly match its historical users')
            signatures = []
            for key in tariff.source_service_keys:
                source_service, mapped = services.get(key), mapped_services.get(key)
                if source_service is None or mapped is None:
                    continue
                try:
                    preset = BUILT_IN_PRESETS.get(mapped.preset_key)
                    roles = {component.key: component.channel_key for component in preset.components}
                    component_keys = dict(mapped.component_map)
                    role_units = {channel.key: channel.unit for channel in preset.channels}
                    if any(value is not None and (not Decimal(value).is_finite() or Decimal(value) < 0)
                           for component in source_service.components for _, value in component.rates):
                        raise ValueError('Invalid source rate')
                    signature = tuple(sorted((component_keys[c.component_id], c.kind, c.unit,
                                              roles.get(component_keys[c.component_id]),
                                              role_units.get(cast(str, roles.get(component_keys[c.component_id]))),
                                              tuple((date, None if value is None else Decimal(value)) for date, value in c.rates))
                                             for c in source_service.components))
                    signatures.append(signature)
                except (ValueError, KeyError, InvalidOperation):
                    reject('tariff-structure', tariff.plan_id, 'Invalid component mapping or rate schedule')
            if signatures and any(signature != signatures[0] for signature in signatures[1:]):
                reject('shared-tariff-mismatch', tariff.plan_id, 'Mapped components or full rate schedules differ')
    bindings: dict[str, tuple[str, str]] = {}
    snapshots = {s.stream_id: s for s in source.streams}
    candidates = dict(source.prior_month_candidates)
    for stream in manifest.streams:
        targets = dict(stream.channels)
        if len(set(targets.values())) != len(targets):
            reject('channel-merge', stream.stream_id, 'Distinct source channels cannot merge')
        for legacy, target in stream.channels:
            if legacy not in channels:
                reject('unknown-channel', legacy, 'Source channel missing')
            if legacy in bindings:
                reject('duplicate-channel', legacy, 'Source channel mapped more than once')
            bindings[legacy] = (stream.stream_id, target)
            if legacy in required_channels and required_channels[legacy] != stream.household_id:
                reject('channel-household', legacy, 'Stream household differs from service')
        if stream.historical_episode is not None:
            try:
                historical_import(manifest, stream, source)
            except (ValueError, ArithmeticError) as error:
                reject('historical-episode', stream.stream_id, str(error))
        snapshot = snapshots.get(stream.stream_id)
        if stream.mode == 'existing':
            if snapshot is None or snapshot.household_id != stream.household_id:
                reject('stream-identity', stream.stream_id, 'Expected existing same-household stream')
            else:
                actual = {c.channel_id: c for c in snapshot.channels}
                if set(actual) != set(targets.values()):
                    reject('stream-channel-coverage', stream.stream_id, 'Existing channel population differs')
                for legacy, target in stream.channels:
                    a, b = channels.get(legacy), actual.get(target)
                    if a and b and (a.role, a.unit) != (b.role, b.unit):
                        reject('stream-channel-structure', target, 'Persisted role/unit differs')
                if snapshot.meter_present != stream.meter_present:
                    reject('stream-presence', stream.stream_id, 'Persisted meter presence differs')
                if not snapshot.complete_continuation:
                    reject('incomplete-continuation', stream.stream_id, 'Real existing state is incomplete')
                for month in snapshot.saved_months:
                    validate_month(month)
                    if month >= manifest.cutover_month:
                        reject('cutover-boundary', stream.stream_id, f'Saved month {month} is not before cutover')
                for month in snapshot.opening_months:
                    validate_month(month)
                    if month > manifest.cutover_month:
                        reject('cutover-boundary', stream.stream_id, f'Opening month {month} is after cutover')
            if stream.opening_values:
                reject('existing-openings', stream.stream_id, 'Existing stream must reuse persisted openings')
        else:
            if snapshot is not None:
                reject('stream-collision', stream.stream_id, 'New stream already exists')
            expected = set(targets.values()) if stream.meter_present and stream.historical_episode is None else set()
            if set(dict(stream.opening_values)) != expected:
                reject('opening-coverage', stream.stream_id, 'Opening values must exactly cover present channels')
            if stream.meter_present and not targets:
                reject('opening-coverage', stream.stream_id, 'Present meter requires channels')
            candidate = candidates.get(stream.stream_id)
            reused = (candidate is not None and
                      {k: Decimal(v) for k, v in candidate} == {k: Decimal(v) for k, v in stream.opening_values})
            if stream.opening_values and reused and not stream.baseline_confirmed:
                reject('baseline-unconfirmed', stream.stream_id, 'Prior-month baseline requires confirmation')
    if set(bindings) != set(required_channels):
        reject('channel-coverage', 'streams', f'Expected exact current source channels {sorted(required_channels)}')
    for message in source.provenance_errors:
        reject('invalid-provenance', 'metering_charge_provenance', message)
    return tuple(errors)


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


def _opening_number(text: str | None) -> Decimal:
    try:
        number = Decimal(text) if isinstance(text, str) else Decimal('NaN')
    except InvalidOperation as error:
        raise MigrationError('Invalid saved Decimal text') from error
    if not number.is_finite() or number < 0:
        raise MigrationError('Saved quantity/endpoint must be finite and nonnegative')
    return number


def _historical_import(manifest: MigrationManifest, stream: StreamMapping, source: SourceInventory) -> HistoricalImport:
    """Resolve only explicit continuity evidence; never infer a physical episode."""
    option = stream.historical_episode
    if option is None:
        raise MigrationError('Explicit historical episode required')
    if manifest.version not in (2, 3) or stream.mode != 'new' or not stream.meter_present or stream.baseline_confirmed or stream.opening_values:
        raise MigrationError('Historical episode requires v2 or v3/new/present and no cutover openings or baseline confirmation')
    targets = dict(stream.channels)
    if not targets or set(targets) & set(source.real_episode_channels):
        raise MigrationError('Historical channels missing or have real episode authority')
    endpoints = tuple(sorted((e for e in source.endpoints if e.channel_id in targets), key=lambda e: (e.month, e.channel_id)))
    if not endpoints:
        raise MigrationError('Historical episode has no saved endpoints')
    if len({(e.channel_id, e.month) for e in endpoints}) != len(endpoints):
        raise MigrationError('Conflicting saved endpoints')
    earliest = min(e.month for e in endpoints)
    if option.opening_month >= manifest.cutover_month or option.opening_month > earliest:
        raise MigrationError('Historical opening must precede cutover and not follow earliest endpoint')
    first = {e.channel_id: e for e in endpoints if e.month == earliest}
    if option.baseline_kind != 'manual' and (option.opening_month != earliest or set(first) != set(targets)):
        raise MigrationError('Source-derived baseline requires complete earliest endpoint coverage')
    openings = dict(option.opening_values)
    evidence = []
    if option.baseline_kind == 'derived_saved_quantity':
        if openings:
            raise MigrationError('Derived baseline must not supply operator openings')
        channel_definitions = {c.channel_id: c for c in source.channels}
        service_channels = {s.service_key: set(s.channel_ids) for s in source.services}
        # Unknown saved metered identities in a participating service are ambiguous.
        for line in source.saved_lines:
            if line.month == earliest and line.charge_kind == 'metered' and service_channels.get(line.service_key, set()) & set(targets):
                if line.component_id is None or line.channel_id is None or line.catalog_kind != 'metered':
                    raise MigrationError(f'{line.source_pk}: unknown/contradictory metered component')
        for channel, target in targets.items():
            groups: dict[tuple[str, str], list[SavedMeteredLine]] = {}
            for line in source.saved_lines:
                if line.month == earliest and line.channel_id == channel:
                    if line.charge_kind != 'metered' or line.catalog_kind != 'metered' or line.unit != line.catalog_unit:
                        raise MigrationError(f'{line.source_pk}: incompatible saved component kind/unit')
                    definition = channel_definitions.get(channel)
                    if definition is None or (line.unit and line.unit != definition.unit):
                        raise MigrationError(f'{line.source_pk}: incompatible measurement unit')
                    groups.setdefault((line.service_key, line.component_key), []).append(line)
            if not groups:
                raise MigrationError(f'{channel}/{earliest}: missing saved metered quantity')
            candidates = []
            refs = [first[channel].source_pk]
            for (service, component), lines in sorted(groups.items()):
                refs.extend(line.source_pk for line in lines)
                if len(lines) == 1 and lines[0].interval_start is None and lines[0].interval_end is None:
                    quantity = _opening_number(lines[0].quantity)
                else:
                    expected = date.fromisoformat(earliest + '-01')
                    end = (expected.replace(day=28) + timedelta(days=4)).replace(day=1)
                    quantity = Decimal(0)
                    for line in sorted(lines, key=lambda row: row.interval_start or ''):
                        if line.interval_start is None or line.interval_end is None:
                            raise MigrationError(f'{line.source_pk}: mixed split/unsplit quantity')
                        start, last = date.fromisoformat(line.interval_start), date.fromisoformat(line.interval_end)
                        if start != expected or last < start or last >= end:
                            raise MigrationError(f'{line.source_pk}: overlapping/gapped saved intervals')
                        expected = last + timedelta(days=1)
                        quantity += _opening_number(line.quantity)
                    if expected != end:
                        raise MigrationError(f'{channel}/{earliest}: incomplete saved intervals')
                candidates.append((service + '/' + component, str(quantity)))
            quantities = {_opening_number(q) for _, q in candidates}
            if len(quantities) != 1:
                raise MigrationError(f'{channel}/{earliest}: conflicting component quantities')
            quantity = next(iter(quantities))
            endpoint = _opening_number(first[channel].value)
            if quantity == 0:
                prior_month = (date.fromisoformat(earliest + '-01') - timedelta(days=1)).strftime('%Y-%m')
                prior = [e for e in source.endpoints if e.channel_id == channel and e.month == prior_month]
                if len(prior) != 1 or _opening_number(prior[0].value) != endpoint:
                    raise MigrationError(f'{channel}/{earliest}: unsupported zero without prior endpoint evidence')
            opening = endpoint - quantity
            if opening < 0:
                raise MigrationError(f'{channel}/{earliest}: negative derived opening')
            openings[target] = str(opening)
            evidence.append((target, str(endpoint), str(quantity), tuple(candidates), tuple(refs)))
    elif set(openings) != set(targets.values()):
        raise MigrationError('Historical openings require complete channel coverage')
    if option.baseline_kind == 'earliest_saved':
        if any(_opening_number(openings[target]) != _opening_number(first[channel].value) for channel, target in targets.items()):
            raise MigrationError('Earliest baseline must equal saved endpoints')
    last_values = {channel: _opening_number(openings[target]) for channel, target in targets.items()}
    for endpoint in endpoints:
        validate_month(endpoint.month)
        number = _opening_number(endpoint.value)
        if endpoint.month >= manifest.cutover_month or number < last_values[endpoint.channel_id]:
            raise MigrationError(f'{endpoint.source_pk}: decreasing endpoint or endpoint after cutover')
        last_values[endpoint.channel_id] = number
    imported = tuple(e for e in endpoints if option.baseline_kind != 'earliest_saved' or e.month != earliest)
    return HistoricalImport(option.opening_month, tuple(sorted(openings.items())), imported, tuple(evidence))


def historical_import(manifest: MigrationManifest, stream: StreamMapping, source: SourceInventory) -> HistoricalImport:
    """Use enough precision for exact saved decimal additions and subtraction."""
    numbers = []
    for text in [e.value for e in source.endpoints] + [line.quantity for line in source.saved_lines]:
        try:
            number = Decimal(text) if isinstance(text, str) else Decimal('NaN')
        except InvalidOperation:
            continue
        if number.is_finite():
            numbers.append(number)
    highest = max((number.adjusted() for number in numbers), default=0)
    lowest = min((int(number.as_tuple().exponent) for number in numbers), default=0)
    with localcontext() as context:
        context.prec = max(28, highest - lowest + len(str(len(numbers))) + 10)
        resolved = _historical_import(manifest, stream, source)
        from core.metering import (
            ChannelValue,
            MeasurementChannel,
            MeasurementStream,
            MeterBoundary,
            MeterEpisode,
            MonthlyReading,
            calculate_monthly_consumption,
        )
        channels = {c.channel_id: c for c in source.channels}
        physical = MeasurementStream(stream.stream_id, stream.household_id, tuple(MeasurementChannel(target, channels[legacy].role, channels[legacy].unit) for legacy, target in stream.channels))
        grouped: dict[str, list[ChannelValue]] = {}
        targets = dict(stream.channels)
        for endpoint in resolved.endpoints:
            grouped.setdefault(endpoint.month, []).append(ChannelValue(targets[endpoint.channel_id], Decimal(endpoint.value)))
        episode = MeterEpisode('validated-import', stream.stream_id, MeterBoundary(resolved.opening_month, 0), tuple(ChannelValue(k, Decimal(v)) for k, v in resolved.openings), readings=tuple(MonthlyReading(month, tuple(values)) for month, values in sorted(grouped.items())))
        calculate_monthly_consumption(physical, (episode,), manifest.cutover_month)
        return resolved
