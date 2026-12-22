"""Transfer explicitly mapped archive, configuration, periods, and ledger facts."""
from collections import defaultdict
from dataclasses import asdict, replace
from decimal import Decimal
from typing import Any

import db_utility_configuration
from adapters.household_migration.encoding import encode_json
from adapters.household_migration.rows import (
    encode_primary_key,
    quote_identifier,
    read_rows,
)
from adapters.household_migration.source_periods import period_population
from adapters.household_migration_history import encode_imported_history
from adapters.normalized_periods import previous_readings
from adapters.sqlite_catalog_reader import load_utility_definition
from adapters.sqlite_households.plans import insert_plan
from adapters.sqlite_households.saved_state import charge_write_scope
from adapters.sqlite_metering import SQLiteMetering
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
)
from core.household_migration.encoding import canonical_digest, canonical_value
from core.household_migration.families import SOURCE_FAMILIES
from core.household_migration.historical_measurements import historical_import
from core.household_migration.manifest import serialize_manifest
from core.household_migration.records import MigrationError
from core.households import HouseholdPlan, preset_structure_signature
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.period_workflow import NamedValue, UtilityPeriodInput
from core.service_presets import BUILT_IN_PRESETS


def stable_id(migration_id, table, primary_key):
    return 'migration-' + canonical_digest((migration_id, table, primary_key))


def _insert(conn, table, values):
    conn.execute(f'INSERT INTO {quote_identifier(table)} ({",".join(map(quote_identifier, values))}) VALUES ({",".join("?" for _ in values)})', tuple(values.values()))


def _record_key(conn, manifest, table, row, target, identity):
    columns, _ = read_rows(conn, table)
    if not columns:
        raise MigrationError('Copied family lacks a stable key: ' + table)
    conn.execute('INSERT INTO household_migration_keys VALUES (?,?,?,?,?)', (manifest.migration_id, table, encode_primary_key(row, columns), target, encode_json(identity)))


def archive_source(conn, manifest):
    for table in SOURCE_FAMILIES:
        columns, rows = read_rows(conn, table)
        for index, row in enumerate(rows):
            pk = encode_primary_key(row, columns) if columns else encode_json(canonical_value((index,)))
            conn.execute('INSERT INTO household_migration_source_rows VALUES (?,?,?,?)', (manifest.migration_id, table, pk, encode_json(canonical_value(tuple(row.values())))))


def transfer_configuration(conn, manifest, source):
    source_services = {r['key']: dict(r) for r in conn.execute('SELECT * FROM utility_services')}
    if manifest.version == 3:
        for provider in manifest.providers:
            conn.execute('INSERT INTO metering_suppliers(supplier_id,name) VALUES (?,?) ON CONFLICT(supplier_id) DO NOTHING', (provider.provider_id, provider.name))
        for service in manifest.catalog_services:
            conn.execute('INSERT INTO utility_catalog_services(catalog_service_id,title) VALUES (?,?) ON CONFLICT(catalog_service_id) DO NOTHING', (service.catalog_service_id, service.title))
        for membership in manifest.provider_services:
            conn.execute('INSERT INTO utility_provider_services(provider_id,catalog_service_id) VALUES (?,?) ON CONFLICT(provider_id,catalog_service_id) DO NOTHING', (membership.provider_id, membership.catalog_service_id))
    for household in manifest.households:
        if not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (household.household_id,)).fetchone():
            conn.execute('INSERT INTO metering_households VALUES (?,?,?)', (household.household_id, household.name, household.address))
        conn.execute('INSERT INTO household_migration_households VALUES (?,?,?)', (manifest.migration_id, household.household_id, manifest.cutover_month))
    if manifest.version == 3:
        for account in manifest.supplier_accounts:
            conn.execute('INSERT INTO metering_supplier_accounts(supplier_account_id,household_id,supplier_id,account_number) VALUES (?,?,?,?) ON CONFLICT(supplier_account_id) DO NOTHING', (account.supplier_account_id, account.household_id, account.provider_id, account.account_number))
    accounts = {a.source_account_key: a for a in manifest.accounts}
    for account in manifest.accounts:
        conn.execute('INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES (?,?,?,?)', (account.account_id, account.household_id, account.title, account.supplier_account_id))
    if manifest.version == 3:
        for tariff in manifest.tariffs:
            if not tariff.fixed_rates:
                continue
            if conn.execute('SELECT 1 FROM household_plans WHERE plan_id=?', (tariff.plan_id,)).fetchone():
                continue
            component = TariffComponentDefinition('recurring', tariff.name, ChargeKind.FIXED, rates=tuple(TariffRateDefinition(day, Decimal(amount)) for day, amount in tariff.fixed_rates))
            plan = HouseholdPlan(tariff.plan_id, tariff.name, 'service', (component,), tariff.provider_id)
            insert_plan(conn, plan, {})
            conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin) VALUES (?,?,?,'explicit')", (tariff.plan_id, tariff.provider_id, tariff.catalog_service_id))
    for service in manifest.services:
        original = source_services[service.source_service_key]
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,catalog_service_id,title,sort_order) VALUES (?,?,?,?,?,?,?)', (service.service_id, service.household_id, preset.key, preset.version, service.catalog_service_id, service.title, original['sort_order']))
        definition = load_utility_definition(conn, service.source_service_key)
        if definition is None:
            raise MigrationError('Source service definition missing')
        component_map = dict(service.component_map)
        active = {str(r['id']): r['key'] for r in conn.execute('SELECT id,key FROM tariff_components WHERE service_key=? AND active=1', (service.source_service_key,))}
        key_map = {active[c]: target for c, target in component_map.items()}
        target_components = []
        from dataclasses import replace
        preset_components = {c.key: c for c in preset.components}
        for component in definition.components:
            target = key_map[component.key]
            target_components.append(replace(component, key=target, channel_key=preset_components[target].channel_key))
        tariff = next((t for t in manifest.tariffs if t.plan_id == service.plan_id), None)
        plan = HouseholdPlan(service.plan_id, tariff.name if tariff else service.title, preset_structure_signature(preset), tuple(target_components), service.provider_id)
        if not conn.execute('SELECT 1 FROM household_plans WHERE plan_id=?', (service.plan_id,)).fetchone():
            insert_plan(conn, plan, {c.key: c.unit for c in preset.channels})
            if tariff is not None:
                conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin) VALUES (?,?,?,'explicit')", (tariff.plan_id, tariff.provider_id, tariff.catalog_service_id))
                conn.executemany('INSERT INTO utility_plan_roles(plan_id,role_key,title,unit) VALUES (?,?,?,?)', [(tariff.plan_id, c.key, c.title, c.unit) for c in preset.channels])
        # Historical FK ownership is technical; activity begins only at cutover.
        months = [r[0] for r in conn.execute('SELECT period FROM charges WHERE service_key=?', (service.source_service_key,))]
        assignment = min(months + [manifest.cutover_month])
        account = accounts[original['account_key']]
        historical_fixed = manifest.version == 3 and service.fixed_from_first_saved_month
        if manifest.version < 3 or (assignment != manifest.cutover_month and not historical_fixed):
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id) VALUES (?,?,?,?,?,?)', (service.household_id, service.service_id, assignment, account.account_id, service.submission_supplier_account_id, service.plan_id))
        if manifest.version == 3:
            fixed_months = (assignment, manifest.cutover_month) if historical_fixed and assignment != manifest.cutover_month else (manifest.cutover_month,)
            conn.executemany('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method) VALUES (?,?,?,?,?,?,?,?)', (
                (service.household_id, service.service_id, month, account.account_id, service.submission_supplier_account_id, service.cutover_plan_id, service.provider_id, service.cutover_method)
                for month in fixed_months
            ))
        elif assignment != manifest.cutover_month:
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id) VALUES (?,?,?,?,?,?)', (service.household_id, service.service_id, manifest.cutover_month, account.account_id, service.submission_supplier_account_id, service.plan_id))
        conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (service.household_id, service.service_id, manifest.cutover_month, int(service.cutover_active)))
        _record_key(conn, manifest, 'utility_services', original, 'household_services', service.service_id)
        for row in conn.execute('SELECT * FROM tariff_components WHERE service_key=? AND active=1 ORDER BY id', (service.source_service_key,)):
            target = component_map[str(row['id'])]
            _record_key(conn, manifest, 'tariff_components', row, 'household_plan_components', (service.plan_id, target))
            for rate in conn.execute('SELECT * FROM tariff_rates WHERE component_id=?', (row['id'],)):
                _record_key(conn, manifest, 'tariff_rates', rate, 'household_plan_rates', (service.plan_id, target, rate['effective_from']))
            default = conn.execute('SELECT * FROM quantity_defaults WHERE component_id=?', (row['id'],)).fetchone()
            if default is not None and row['charge_kind'] == 'quantity':
                conn.execute('INSERT INTO household_quantity_defaults VALUES (?,?,?,?)', (service.household_id, service.service_id, target, default['value']))
                _record_key(conn, manifest, 'quantity_defaults', default, 'household_quantity_defaults', (service.household_id, service.service_id, target))
    _streams(conn, manifest, source)
    stream_channels = {legacy: (s.stream_id, target) for s in manifest.streams for legacy, target in s.channels}
    for service in manifest.services:
        for source_component, target_component in service.component_map:
            row = conn.execute('SELECT charge_kind,channel_id FROM tariff_components WHERE id=?', (source_component,)).fetchone()
            if row['charge_kind'] == 'metered':
                stream, channel = stream_channels[str(row['channel_id'])]
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (service.household_id, service.service_id, target_component, stream, channel))
    if manifest.version == 3:
        db_utility_configuration.backfill(conn)
        for service in manifest.services:
            if service.cutover_method != 'metered':
                continue
            preset = BUILT_IN_PRESETS.get(service.preset_key)
            roles = {component.key: component.channel_key for component in preset.components}
            for source_component, target_component in service.component_map:
                row = conn.execute('SELECT charge_kind,channel_id FROM tariff_components WHERE id=?', (source_component,)).fetchone()
                if row['charge_kind'] == 'metered':
                    stream, channel = stream_channels[str(row['channel_id'])]
                    conn.execute('DELETE FROM utility_source_terms WHERE service_id=? AND component_key=? AND effective_month=?', (service.service_id, target_component, manifest.cutover_month))
                    conn.execute("INSERT INTO utility_measurement_bindings(household_id,service_id,component_key,effective_month,role_key,operation,origin) VALUES (?,?,?,?,?,'single','explicit') ON CONFLICT(service_id,component_key,effective_month) DO UPDATE SET role_key=excluded.role_key,operation='single',origin='explicit'", (service.household_id, service.service_id, target_component, manifest.cutover_month, roles[target_component]))
                    conn.execute('INSERT INTO utility_source_terms(service_id,component_key,effective_month,stream_id,channel_id) VALUES (?,?,?,?,?)', (service.service_id, target_component, manifest.cutover_month, stream, channel))
        db_utility_configuration.initialize_catalogue_meters(conn)
        db_utility_configuration.upgrade_catalogue_registers(conn)
    return source_services


def _streams(conn, manifest, source):
    channels = {c.channel_id: c for c in source.channels}
    for stream in manifest.streams:
        if stream.mode == 'new':
            conn.execute('INSERT INTO metering_streams(stream_id,household_id) VALUES (?,?)', (stream.stream_id, stream.household_id))
            for index, (legacy, target) in enumerate(stream.channels):
                channel = channels[legacy]
                conn.execute('INSERT INTO metering_channels VALUES (?,?,?,?,?)', (stream.stream_id, target, channel.role, channel.unit, index))
            if stream.meter_present:
                imported = historical_import(manifest, stream, source) if stream.historical_episode else None
                opening_month = imported.opening_month if imported else manifest.cutover_month
                openings = imported.openings if imported else stream.opening_values
                episode_id = stable_id(manifest.migration_id, 'historical_episode', stream.stream_id)
                episode = MeterEpisode(episode_id, stream.stream_id, MeterBoundary(opening_month, 0), tuple(ChannelValue(k, Decimal(v)) for k, v in openings))
                grouped = defaultdict(list)
                if imported:
                    targets = dict(stream.channels)
                    for endpoint in imported.endpoints:
                        grouped[endpoint.month].append(ChannelValue(targets[endpoint.channel_id], Decimal(endpoint.value)))
                episode = replace(episode, readings=tuple(MonthlyReading(month, tuple(values)) for month, values in sorted(grouped.items())))
                physical = MeasurementStream(stream.stream_id, stream.household_id, tuple(MeasurementChannel(target, channels[legacy].role, channels[legacy].unit) for legacy, target in stream.channels))
                calculate_monthly_consumption(physical, (episode,), manifest.cutover_month)
                conn.execute('INSERT INTO metering_episodes VALUES (?,?,?,?,NULL,NULL)', (episode_id, stream.stream_id, opening_month, 0))
                SQLiteMetering._write_values(conn, episode, 'opening', opening_month, episode.opening_values)
                for reading in episode.readings:
                    conn.execute('INSERT INTO metering_reading_months VALUES (?,?)', (episode_id, reading.month))
                    SQLiteMetering._write_values(conn, episode, 'monthly', reading.month, reading.values)
        conn.execute('INSERT INTO household_migration_streams VALUES (?,?,?,?)', (manifest.migration_id, stream.stream_id, stream.household_id, manifest.cutover_month))
        if manifest.version == 3:
            conn.execute("INSERT INTO utility_meter_metadata(stream_id,household_id,service_type_id,name,origin) VALUES (?,?,NULL,?,'explicit') ON CONFLICT(stream_id) DO NOTHING", (stream.stream_id, stream.household_id, stream.display_name))
            conn.execute("UPDATE utility_meter_metadata SET name=?,service_type_id=NULL,origin='explicit' WHERE stream_id=? AND origin='legacy' AND name=''", (stream.display_name, stream.stream_id))
            for _, target in stream.channels:
                unit = conn.execute('SELECT unit FROM metering_channels WHERE stream_id=? AND channel_id=?', (stream.stream_id, target)).fetchone()[0]
                conn.execute('INSERT INTO utility_meter_capabilities(stream_id,channel_id,unit) VALUES (?,?,?) ON CONFLICT(stream_id,channel_id) DO NOTHING', (stream.stream_id, target, unit))


def transfer_periods(conn, manifest):
    populations = period_population(conn, manifest)
    for row in conn.execute('SELECT * FROM periods ORDER BY period'):
        for household in populations[row['period']]:
            conn.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', (household, row['period']))
            _record_key(conn, manifest, 'periods', row, 'household_periods', (household, row['period']))


def transfer_charges(conn, manifest, originals, details, inject):
    accounts = {a.source_account_key: a for a in manifest.accounts}
    mappings = {s.source_service_key: s for s in manifest.services}
    for index, row in enumerate(conn.execute('SELECT * FROM charges ORDER BY period,service_key').fetchall()):
        service = mappings[row['service_key']]
        original = originals[row['service_key']]
        detail, projected = details[(row['period'], row['service_key'])]
        account = accounts[original['account_key']]
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        identity = (service.household_id, row['period'], service.service_id)
        assignment = conn.execute('SELECT min(effective_month) FROM household_assignments WHERE household_id=? AND service_id=?', (service.household_id, service.service_id)).fetchone()[0]
        component_map = dict(service.component_map)
        source_components = {str(r['id']): dict(r) for r in conn.execute('SELECT * FROM tariff_components WHERE service_key=?', (row['service_key'],))}
        key_map = {source_components[k]['key']: target for k, target in component_map.items()}
        source_definition = load_utility_definition(conn, row['service_key'])
        if source_definition is None:
            raise MigrationError('Source service definition missing')
        kinds = {component.kind.value for component in source_definition.components}
        billing_method = ('monthly_amount' if original['billing_mode'] == 'billed_only' else
                          'legacy_quantity' if 'quantity' in kinds else
                          'metered' if 'metered' in kinds else
                          'fixed' if kinds else 'monthly_amount')
        roles = {c.key: c for c in preset.channels}
        source_channels = {str(r['id']): r['key'] for r in conn.execute('SELECT id,key FROM meter_channels WHERE service_key=?', (row['service_key'],))}
        channel_map = {}
        for source_id, target in service.component_map:
            component = source_components[source_id]
            if component['channel_id'] is not None:
                target_role = next(c.channel_key for c in preset.components if c.key == target)
                channel_map[source_channels[str(component['channel_id'])]] = target_role
        definition = replace(source_definition, key=service.service_id, channels=tuple(MeterChannelDefinition(c.key,c.title,c.unit,c.show_unit) for c in roles.values()), components=tuple(replace(c,key=key_map[c.key],channel_key=channel_map.get(c.channel_key)) for c in source_definition.components))
        # Preserve the source format’s latest earlier reading for each channel.
        previous = previous_readings(conn, row['period'], {key: identity for identity, key in source_channels.items()})
        current = tuple(NamedValue(channel_map[r['key']], Decimal(r['value'])) for r in conn.execute('SELECT c.key,r.value FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id WHERE r.period=? AND c.service_key=? AND c.active=1', (row['period'], row['service_key'])) if r['key'] in channel_map)
        previous = tuple(NamedValue(channel_map[key], value) for key, value in previous.items() if key in channel_map)
        quantities = tuple(NamedValue(component_map[str(r['component_id'])], Decimal(r['value'])) for r in conn.execute('SELECT q.* FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id WHERE q.period=? AND c.service_key=? AND c.active=1', (row['period'], row['service_key'])) if str(r['component_id']) in component_map)
        episode = detail.episode_provenance
        metered = None if episode is None else tuple(NamedValue(key_map[v.key], v.value) for v in episode.metered_quantities)
        earlier = conn.execute('SELECT 1 FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id WHERE c.service_key=? AND r.period<? LIMIT 1', (row['service_key'], row['period'])).fetchone() is not None
        eligible = earlier or episode is not None
        raw_provenance = conn.execute('SELECT * FROM metering_charge_provenance WHERE period=? AND service_key=?', (row['period'], row['service_key'])).fetchone()
        raw_source = {'charge': dict(row), 'service': original, 'provenance': None if raw_provenance is None else dict(raw_provenance), 'manifest': serialize_manifest(manifest), 'projection': asdict(projected), 'source_order': [k for k in details if k[0] == row['period']].index((row['period'], row['service_key']))}
        payload = encode_imported_history(detail, definition, UtilityPeriodInput(service.service_id, readings=current, quantities=quantities), previous_readings=previous, metered_quantities=metered, raw_source=raw_source, calculated_eligible=eligible)
        with charge_write_scope(conn, 'period_save', (identity,)):
            conn.execute('''INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,provider_id,catalog_service_id,billing_method,assignment_month,preset_key,preset_version,title,payment_account_text,submission_account_text,payment_supplier_account_id,submission_supplier_account_id,calculated,billed,obligation_basis)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (*identity, account.account_id, service.plan_id, service.provider_id, service.catalog_service_id, billing_method, assignment, preset.key, preset.version, detail.title, detail.account_number, detail.reading_account_number, account.supplier_account_id, service.submission_supplier_account_id, row['calculated'], row['billed'], original['obligation_basis']))
            for line in conn.execute('SELECT * FROM charge_lines WHERE period=? AND service_key=? ORDER BY line_index', (row['period'],row['service_key'])).fetchall():
                target_key = key_map.get(line['component_key'], line['component_key'])
                conn.execute('INSERT INTO household_charge_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (*identity, line['line_index'], target_key, line['title'], line['charge_kind'], line['unit'], line['quantity'], line['rate'], line['amount'], line['interval_start'], line['interval_end']))
                _record_key(conn, manifest, 'charge_lines', line, 'household_charge_lines', (*identity,line['line_index']))
            for quantity in conn.execute('SELECT q.* FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id WHERE q.period=? AND c.service_key=?', (row['period'],row['service_key'])).fetchall():
                if str(quantity['component_id']) in component_map:
                    target_key = component_map[str(quantity['component_id'])]
                    conn.execute('INSERT INTO household_charge_inputs VALUES (?,?,?,?,?)', (*identity,target_key,quantity['value']))
                    _record_key(conn, manifest, 'charge_quantities', quantity, 'household_charge_inputs', (*identity,target_key))
            conn.execute('INSERT INTO household_charge_provenance VALUES (?,?,?,?,?)', (*identity,1,payload))
        conn.execute('INSERT INTO household_migration_charge_facts VALUES (?,?,?,?,?)', (manifest.migration_id,*identity,int(eligible)))
        _record_key(conn, manifest, 'charges', row, 'household_charges', identity)
        if index == 0:
            inject('after_first_charge')


def transfer_ledger(conn, manifest, inject):
    accounts = {a.source_account_key: a for a in manifest.accounts}
    services = {s.source_service_key: s for s in manifest.services}
    for table, target in (('account_payments','household_payments'), ('account_balance_adjustments','household_adjustments')):
        for row in conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall():
            account = accounts[row['account_key']]
            identity = stable_id(manifest.migration_id, table, row['id'])
            values: dict[str, Any] = dict(fact_id=identity,household_id=account.household_id,account_id=account.account_id,effective_month=row['period'],amount=row['amount'])
            if table == 'account_payments':
                source_service = row['source_service_key']
                source_month = (row['source_period'] or row['period']) if source_service else None
                values.update(paid_date=row['paid_date'],source_month=source_month,source_service_id=None if source_service is None else services[source_service].service_id)
            else:
                values.update(reason=row['reason'],created_at=row['created_at'])
            _insert(conn,target,values)
            _record_key(conn,manifest,table,row,target,identity)
            inject('midway_ledger')
    for row in conn.execute('SELECT * FROM charge_skips ORDER BY id').fetchall():
        service = services[row['service_key']]
        identity = stable_id(manifest.migration_id,'charge_skips',row['id'])
        _insert(conn,'household_skips',dict(fact_id=identity,household_id=service.household_id,month=row['period'],service_id=service.service_id))
        _record_key(conn,manifest,'charge_skips',row,'household_skips',identity)
    for table,target,parent,key in (('account_payment_reversals','household_payment_reversals','account_payments','payment_id'), ('account_balance_adjustment_reversals','household_adjustment_reversals','account_balance_adjustments','adjustment_id'), ('charge_skip_reversals','household_skip_reversals','charge_skips','skip_id')):
        for row in conn.execute(f'SELECT * FROM {table}').fetchall():
            original = conn.execute(f'SELECT * FROM {parent} WHERE id=?', (row[key],)).fetchone()
            if parent == 'charge_skips':
                household = services[original['service_key']].household_id
            else:
                household = accounts[original['account_key']].household_id
            identity = stable_id(manifest.migration_id,parent,row[key])
            values = dict(fact_id=identity,household_id=household,reason=row['reason'],created_at=row['created_at'])
            if parent != 'charge_skips':
                values['account_id'] = accounts[original['account_key']].account_id
            _insert(conn,target,values)
            _record_key(conn,manifest,table,row,target,identity)
