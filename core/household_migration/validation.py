"""Validate explicit mappings against complete migration source facts."""
import json
import re
from decimal import Decimal, InvalidOperation
from typing import cast

from core.household_migration.encoding import canonical_digest
from core.household_migration.families import (
    HOUSEHOLD_ARCHIVE_TABLE,
    MIGRATION_FAMILIES,
    OPTIONAL_TARGET_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
)
from core.household_migration.historical_measurements import historical_import
from core.household_migration.records import (
    AccountMapping,
    Diagnostic,
    MigrationManifest,
    SourceInventory,
)
from core.household_migration.schema import schema_equal
from core.households import imported_register_number, validate_month
from core.service_catalogue import effective_provider_cutoff
from core.service_presets import BUILT_IN_PRESETS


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
    recognized = required | set(MIGRATION_FAMILIES) | {HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES}
    for name in sorted(required - set(schemas)):
        reject('missing-supported-schema', name, 'Supported fixture signature missing')
    for name in sorted(required - set(tables)):
        reject('missing-family', name, 'Required source/target table missing')
    for table in source.tables:
        if table.name not in recognized:
            reject('unknown-family', table.name, 'Unclassified user table')
        elif table.name in (HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES) and table.name not in schemas:
            reject('missing-supported-schema', table.name, 'Supported fixture signature missing')
        elif table.name in schemas and not schema_equal(table.schema, schemas[table.name]):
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
                    migrated_role = imported_register_number(a.role) if a and manifest.version == 3 else None
                    if a and b and (a.unit != b.unit or b.role not in (a.role, migrated_role)):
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
