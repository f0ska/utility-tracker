"""Versioned household migration manifest codec."""
import hashlib
import json
import re
from dataclasses import asdict
from datetime import date
from decimal import Decimal, InvalidOperation

from core.household_migration.encoding import parse_saved_decimal, unique_json_object
from core.household_migration.records import (
    AccountMapping,
    CatalogServiceDeclaration,
    HistoricalEpisode,
    HouseholdMapping,
    MigrationError,
    MigrationManifest,
    ProviderDeclaration,
    ProviderServiceDeclaration,
    ServiceMapping,
    StreamMapping,
    SupplierAccountDeclaration,
    TariffDeclaration,
)
from core.households import validate_month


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


def parse_manifest(raw: str | dict) -> MigrationManifest:
    """Validate versioned JSON syntax and scalar types; no database access."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, object_pairs_hook=unique_json_object)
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
                            parse_saved_decimal(text)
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
