"""Preparation and commit of canonical subscription configuration."""
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.provider_availability import (
    list_cutoffs,
    subscription_cutoffs,
)
from adapters.sqlite_metering import SQLiteMetering
from application.household_storage import (
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
)
from core.catalog import (
    ChargeKind,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    assert_measurement_compatible,
    assert_service_method_compatible,
    resolve_effective,
)

from .accounts import supplier_for_account
from .availability import require_available_provider_service
from .collection import (
    check_gained_streams,
    finish_collection_change,
    service_use_before,
    subscription_collection_before,
)
from .plans import requirement_plan, service_tariff_plan
from .records import (
    identity_rows,
    read_histories,
    read_service,
    require_household_status,
    required_name,
    retain_displaced_account,
)
from .reporting_month import earliest_desktop_month
from .resolution import (
    binding_semantics,
    effective_installation_sources,
    measurement_bindings,
    reject_removed_meter_sources,
    resolve_subscription,
)
from .saved_state import (
    saved_months,
)
from .stream_ownership import assert_household_stream


def prepare_subscription(
    conn: sqlite3.Connection, command: ServiceSetup | ServiceChange,
) -> ServiceConfigurationPreparation:
    from db_household_migration import assert_cutover
    household, month = command.household_id, command.effective_month
    assert_cutover(conn, household, month)
    require_household_status(conn, household, archived=False)
    service = None if isinstance(command, ServiceSetup) else read_service(conn, household, command.service_id)
    catalog_id = command.catalog_service_id if service is None else (service.catalog_service_id or command.catalog_service_id)
    if catalog_id is None:
        raise HouseholdError('Catalogue service configuration required')
    if service is not None and service.catalog_service_id is not None and command.catalog_service_id not in (None, service.catalog_service_id):
        raise HouseholdError('Subscription catalogue service cannot change')
    if service is not None and service.catalog_service_id is None:
        evidence = conn.execute('''SELECT p.catalog_service_id FROM household_assignments a
            JOIN utility_plan_metadata p ON p.plan_id=a.plan_id
            WHERE a.household_id=? AND a.service_id=? AND p.catalog_service_id IS NOT NULL
            UNION SELECT catalog_service_id FROM household_charges
            WHERE household_id=? AND service_id=? AND catalog_service_id IS NOT NULL''', (household, service.service_id, household, service.service_id))
        if any(row[0] != catalog_id for row in evidence):
            raise HouseholdError('Catalogue service conflicts with historical evidence')
    require_available_provider_service(conn, command.provider_id, catalog_id, month)
    account = conn.execute('SELECT s.supplier_id FROM household_accounts a JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.household_id=? AND a.account_id=? AND s.household_id=?', (household, command.account_id, household)).fetchone()
    if account is None or account[0] != command.provider_id:
        raise HouseholdError('Provider and household account disagree')
    if command.submission_supplier_account_id is not None:
        supplier_for_account(conn, household, command.submission_supplier_account_id)
    plan = service_tariff_plan(conn, command.plan_id) if command.plan_id else None
    assert_service_method_compatible(command.billing_method, plan, command.provider_id, catalog_id)
    if any(b.effective_month != month for b in command.bindings):
        raise HouseholdError('Measurement boundary differs from command')
    if service is not None and any(b.agreement_id != service.service_id for b in command.bindings):
        raise HouseholdError('Foreign measurement agreement')
    capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE s.household_id=?', (household,)))
    if plan is not None:
        assert_measurement_compatible(plan, command.bindings, capabilities)
    for b in command.bindings:
        for source in b.sources:
            assert_household_stream(conn, household, source.stream_id)
    retained = {(b.component_key, source) for b in measurement_bindings(conn, household, service.service_id, month)
                for source in b.sources} if service is not None else set()
    reject_removed_meter_sources(conn, household, (
        source for b in command.bindings for source in b.sources
        if (b.component_key, source) not in retained
    ))
    saved = tuple(saved_months(conn, household, month))
    if service is None and saved:
        raise HouseholdError('New service affects saved household months')
    if service is not None:
        next_event = conn.execute('SELECT min(effective_month) FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month>?', (household, service.service_id, month)).fetchone()[0]
        if any(next_event is None or m < next_event for m in saved):
            current = resolve_subscription(conn, household, service.service_id, month)
            if _canonical_semantics(current) != _command_semantics(command):
                raise HouseholdError('Configuration change affects saved month')
        events = {month, *saved}
        for table in ('household_assignments', 'household_activity', 'utility_measurement_bindings', 'household_manual_meter_bindings'):
            events.update(r[0] for r in conn.execute(f'SELECT effective_month FROM {table} WHERE household_id=? AND service_id=? AND effective_month>?', (household, service.service_id, month)))
        assignments, _ = read_histories(conn, household, service.service_id)
        for event in sorted(events):
            later = next_event is not None and event >= next_event
            assignment = resolve_effective(assignments, household, service.service_id, event)
            event_plan_id = assignment.plan_id if later else command.plan_id
            if event_plan_id is None:
                if event in saved and measurement_bindings(conn, household, service.service_id, event):
                    raise HouseholdError('Configuration change affects saved month')
                continue
            event_plan = requirement_plan(conn, event_plan_id)
            bindings = []
            for component in event_plan.components:
                if component.kind is not ChargeKind.METERED:
                    continue
                boundary = conn.execute('SELECT effective_month,role_key,operation FROM utility_measurement_bindings WHERE household_id=? AND service_id=? AND component_key=? AND effective_month>? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (household, service.service_id, component.key, month, event)).fetchone()
                if boundary is None:
                    replacement = next((b for b in command.bindings if b.component_key == component.key), None)
                    if replacement is None:
                        raise HouseholdError('Incomplete future measurement interval')
                    bindings.append(replacement)
                else:
                    sources = tuple(MeterCapability(*r) for r in conn.execute('SELECT t.stream_id,t.channel_id,c.unit FROM utility_source_terms t JOIN metering_channels c USING(stream_id,channel_id) WHERE t.service_id=? AND t.component_key=? AND t.effective_month=? ORDER BY t.stream_id,t.channel_id', (service.service_id, component.key, boundary[0])))
                    bindings.append(MeasurementBinding(service.service_id, component.key, boundary[1], boundary[0], sources, boundary[2]))
            bindings = effective_installation_sources(conn, household, service.service_id, event, bindings, replaced_month=month)
            assert_measurement_compatible(event_plan, tuple(replace(b, effective_month=event) for b in bindings),
                                          capabilities, require_all=False)
            if event in saved and binding_semantics(tuple(bindings)) != binding_semantics(measurement_bindings(conn, household, service.service_id, event)):
                raise HouseholdError('Configuration change affects saved month')
    state: list[tuple[object, ...]] = [('command', command)]
    for table in ('household_services', 'household_assignments', 'household_activity', 'household_accounts', 'household_periods', 'utility_agreements', 'utility_assignment_metadata', 'utility_measurement_bindings', 'household_component_bindings', 'household_manual_meter_bindings', 'household_meter_installations', 'metering_streams'):
        state.append(identity_rows(conn, table, 'household_id', {household}))
    state.append(identity_rows(conn, 'household_charges', 'household_id', {household}))
    plans = {r[0] for r in conn.execute('SELECT plan_id FROM household_assignments WHERE household_id=? AND plan_id IS NOT NULL', (household,))} | ({command.plan_id} - {None})
    providers = {r[0] for r in conn.execute('SELECT provider_id FROM household_assignments WHERE household_id=? AND provider_id IS NOT NULL', (household,))} | {command.provider_id}
    for table, key, ids in (('metering_suppliers','supplier_id',providers), ('utility_catalog_services','catalog_service_id',{catalog_id}), ('utility_provider_services','catalog_service_id',{catalog_id}), ('metering_supplier_accounts','household_id',{household}), ('household_plans','plan_id',plans), ('household_plan_components','plan_id',plans), ('household_plan_rates','plan_id',plans), ('utility_plan_metadata','plan_id',plans), ('utility_plan_roles','plan_id',plans)):
        state.append(identity_rows(conn, table, key, ids))
    streams = {r[0] for r in conn.execute('SELECT stream_id FROM metering_streams WHERE household_id=?', (household,))}
    for table in ('metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities', 'household_stream_collection'):
        state.append(identity_rows(conn, table, 'stream_id', streams))
    ids = {r[0] for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=?', (household,))}
    pertinent_cutoffs = {c for identity in ids for c in subscription_cutoffs(conn, household, identity)}
    pertinent_cutoffs.update(c for c in list_cutoffs(conn) if c.provider_id == command.provider_id
                             and c.catalog_service_id in (None, catalog_id))
    state.append(('provider_cutoffs', frozenset(pertinent_cutoffs)))
    state.append(identity_rows(conn, 'utility_source_terms', 'service_id', ids))
    state.extend(('snapshot', stream, SQLiteMetering._load(conn, stream)) for stream in sorted(streams))
    return ServiceConfigurationPreparation(command, service.revision if service else None, tuple(state))


def _canonical_semantics(resolved):
    a = resolved.assignment
    return (a.account_id, a.provider_id, a.billing_method, a.plan_id, a.submission_supplier_account_id, binding_semantics(resolved.measurement_bindings or ()))


def _command_semantics(command):
    return (command.account_id, command.provider_id, command.billing_method, command.plan_id, command.submission_supplier_account_id, binding_semantics(command.bindings))


def commit_subscription(
    conn: sqlite3.Connection, expected: ServiceConfigurationPreparation, *,
    check_gains: bool, desktop_clock: Callable[[], date] | None,
) -> HouseholdService:
    """Revalidate the preparation on the caller’s write connection."""
    command = expected.command
    if prepare_subscription(conn, command) != expected:
        raise HouseholdConflictError('Service preparation changed')
    household, month = command.household_id, command.effective_month
    if isinstance(command, ServiceSetup):
        identity = uuid4().hex
        title = required_name(command.title or conn.execute('SELECT title FROM utility_catalog_services WHERE catalog_service_id=?', (command.catalog_service_id,)).fetchone()[0])
        conn.execute('INSERT INTO household_services(service_id,household_id,title,sort_order,catalog_service_id) VALUES (?,?,?,?,?)', (identity, household, title, command.sort_order, command.catalog_service_id))
        conn.execute("INSERT INTO utility_agreements(service_id,household_id,connection_id,origin,revision) VALUES (?,?,NULL,'explicit',0)", (identity, household))
        conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (household, identity, month, 1))
        conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,1,'explicit')", (household, identity, month))
        revision, assignment_changed = 0, True
    else:
        identity = command.service_id
        current = resolve_subscription(conn, household, identity, month)
        repairing = current.service.catalog_service_id is None
        if not repairing and _canonical_semantics(current) == _command_semantics(command):
            return current.service
        assignment_changed = repairing or _canonical_semantics(current)[:5] != _command_semantics(command)[:5]
        assert expected.service_revision is not None
        revision = expected.service_revision + 1
        if repairing:
            conn.execute('UPDATE household_services SET catalog_service_id=? WHERE household_id=? AND service_id=? AND catalog_service_id IS NULL', (command.catalog_service_id, household, identity))
    earliest = earliest_desktop_month(desktop_clock) if isinstance(command, ServiceChange) else None
    prior_collection = (subscription_collection_before(conn, household, identity, month)
                        if isinstance(command, ServiceChange) else {})
    gain_horizon = earliest if check_gains else None
    prior_use = service_use_before(conn, household, identity, month, command.bindings)
    if assignment_changed:
        retain_displaced_account(conn, household, identity, month, command.account_id)
        conn.execute('''INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method,revision) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,provider_id=excluded.provider_id,billing_method=excluded.billing_method,revision=excluded.revision''', (household, identity, month, command.account_id, command.submission_supplier_account_id, command.plan_id, command.provider_id, command.billing_method, revision))
        configuration.write_assignment_boundary(conn, household, identity, month, None, command.account_id, command.plan_id)
    conn.execute(
        'DELETE FROM household_manual_meter_bindings WHERE household_id=? AND service_id=? AND effective_month=?',
        (household, identity, month),
    )
    configuration.write_measurement_boundary(conn, household, identity, month, command.bindings)
    conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    conn.execute('UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    check_gained_streams(conn, household, identity, prior_use, gain_horizon)
    finish_collection_change(conn, household, prior_collection, earliest)
    return read_service(conn, household, identity)
