"""Preparation and commit of canonical subscription configuration."""
import json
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
    meter_group_options,
    meter_requirement_groups,
    next_month,
    physical_binding_operation,
    resolve_effective,
)

from .accounts import supplier_for_account
from .availability import require_available_provider_service, service_collecting
from .collection import (
    assert_outstanding_service_intervals,
    check_gained_streams,
    displaced_replacement_sources,
    finish_collection_change,
    outstanding_service_intervals,
    service_use_before,
    subscription_collection_before,
)
from .installations import physical_installations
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
    enforce_group_contribution_intervals,
    measurement_bindings,
    reject_removed_meter_sources,
    resolve_subscription,
)
from .saved_state import (
    has_saved_charges,
    saved_months,
)
from .stream_ownership import assert_household_stream


def prepare_subscription(
    conn: sqlite3.Connection, command: ServiceSetup | ServiceChange,
) -> ServiceConfigurationPreparation:
    from db_household_migration import assert_cutover
    household, month = command.household_id, command.effective_month
    if command.installation_context is not None and command.installation_context.household_id != household:
        raise HouseholdError('Робочий простір змінився; відкрийте форму знову')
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
    handoff = command.dated_handoff if isinstance(command, ServiceChange) else None
    retained = {(b.component_key, source) for b in measurement_bindings(conn, household, service.service_id, month)
                for source in b.sources} if service is not None else set()
    reject_removed_meter_sources(conn, household, (
        source for b in command.bindings for source in b.sources
        if (b.component_key, source) not in retained
        and (handoff is None or not any(source == old for _, old in retained))
    ))
    if handoff is not None and service is not None:
        current = resolve_subscription(conn, household, service.service_id, month)
        old_sources = {(binding.stream_id, binding.channel_id) for binding in current.bindings}
        new_sources = {(source.stream_id, source.channel_id)
                       for binding in command.bindings for source in binding.sources}
        if (current.assignment.provider_id == command.provider_id
                or current.assignment.billing_method != 'metered'
                or not service_collecting(conn, household, service.service_id, month)
                or not old_sources or old_sources != new_sources):
            raise HouseholdError('Зміна за датою потребує іншого постачальника і тих самих джерел обліку')
        if has_saved_charges(conn, household, service.service_id, month, None):
            raise HouseholdError('Зміна постачальника зачіпає збережене нарахування')
    if service is not None:
        if service.ends_on is not None and service.ends_on.isoformat()[:7] <= month:
            raise HouseholdError('Цю угоду вже завершено зміною постачальника')
        if service.starts_on is not None and month <= service.starts_on.isoformat()[:7]:
            if handoff is None or handoff <= service.starts_on:
                raise HouseholdError('Зміна передує початку дії угоди')
    saved = () if handoff is not None else tuple(saved_months(conn, household, month))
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
    for table in ('household_services', 'household_assignments', 'household_activity', 'household_provider_handoffs', 'household_accounts', 'household_periods', 'utility_agreements', 'utility_assignment_metadata', 'utility_measurement_bindings', 'household_component_bindings', 'household_manual_meter_bindings', 'household_meter_installations', 'metering_streams'):
        state.append(identity_rows(conn, table, 'household_id', {household}))
    state.append(identity_rows(conn, 'household_charges', 'household_id', {household}))
    plans = {r[0] for r in conn.execute('SELECT plan_id FROM household_assignments WHERE household_id=? AND plan_id IS NOT NULL', (household,))} | ({command.plan_id} - {None})
    providers = {r[0] for r in conn.execute('SELECT provider_id FROM household_assignments WHERE household_id=? AND provider_id IS NOT NULL', (household,))} | {command.provider_id}
    for table, key, ids in (('metering_suppliers','supplier_id',providers), ('utility_catalog_services','catalog_service_id',{catalog_id}), ('utility_provider_services','catalog_service_id',{catalog_id}), ('metering_supplier_accounts','household_id',{household}), ('household_plans','plan_id',plans), ('household_plan_components','plan_id',plans), ('household_plan_rates','plan_id',plans), ('utility_plan_metadata','plan_id',plans), ('utility_plan_roles','plan_id',plans)):
        state.append(identity_rows(conn, table, key, ids))
    streams = {r[0] for r in conn.execute('SELECT stream_id FROM metering_streams WHERE household_id=?', (household,))}
    for table in ('metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities', 'household_stream_collection'):
        state.append(identity_rows(conn, table, 'stream_id', streams))
    snapshots = tuple(SQLiteMetering._load(conn, stream) for stream in sorted(streams))
    if handoff is None and command.installation_context is not None and plan is not None and command.bindings:
        meters = tuple(meter for snapshot in snapshots for meter in physical_installations(conn, snapshot, month))
        previous = measurement_bindings(conn, household, service.service_id, month) if service is not None else ()
        previous_plan = None
        if service is not None and service.catalog_service_id == catalog_id:
            assignment = resolve_subscription(conn, household, service.service_id, month).assignment
            if assignment.plan_id is not None and assignment.provider_id != command.provider_id:
                try:
                    previous_plan = service_tariff_plan(conn, assignment.plan_id)
                except HouseholdError:
                    pass
        bindings = {binding.component_key: binding for binding in command.bindings}
        used = set()
        for group, options in meter_group_options(plan, meters, previous, previous_plan=previous_plan):
            requested = tuple((frozenset(bindings[key].sources), bindings[key].operation)
                              for key, _, _, _ in group.components)
            selected = next((identities for identities, choices in options.items()
                             if tuple((frozenset(members), physical_binding_operation(members, previous))
                                      for members in choices) == requested), None)
            if selected is None or used.intersection(selected):
                raise HouseholdError('Оберіть сумісний встановлений лічильник для кожної групи.')
            used.update(selected)
    ids = {r[0] for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=?', (household,))}
    pertinent_cutoffs = {c for identity in ids for c in subscription_cutoffs(conn, household, identity)}
    pertinent_cutoffs.update(c for c in list_cutoffs(conn) if c.provider_id == command.provider_id
                             and c.catalog_service_id in (None, catalog_id))
    state.append(('provider_cutoffs', frozenset(pertinent_cutoffs)))
    state.append(identity_rows(conn, 'utility_source_terms', 'service_id', ids))
    state.extend(('snapshot', snapshot.stream.stream_id, snapshot) for snapshot in snapshots)
    return ServiceConfigurationPreparation(command, service.revision if service else None, tuple(state))


def _canonical_semantics(resolved):
    a = resolved.assignment
    return (a.account_id, a.provider_id, a.billing_method, a.plan_id, a.submission_supplier_account_id, binding_semantics(resolved.measurement_bindings or ()))


def _command_semantics(command):
    return (command.account_id, command.provider_id, command.billing_method, command.plan_id, command.submission_supplier_account_id, binding_semantics(command.bindings))


def transfer_provider_switch_meter_history(conn: sqlite3.Connection, command: ServiceChange,
                                           previous_plan_id: str | None) -> None:
    household, service, month = command.household_id, command.service_id, command.effective_month
    following = conn.execute(
        'SELECT min(effective_month) FROM household_assignments '
        'WHERE household_id=? AND service_id=? AND effective_month>?', (household, service, month),
    ).fetchone()[0]
    previous = requirement_plan(conn, previous_plan_id).components if previous_plan_id else ()
    destination = requirement_plan(conn, command.plan_id).components if command.plan_id else ()
    previous = tuple(component for component in previous if component.kind is ChargeKind.METERED)
    destination = tuple(component for component in destination if component.kind is ChargeKind.METERED)
    mapped = {}
    for component in previous:
        targets = [candidate.key for candidate in destination
                   if (candidate.channel_key, candidate.unit) == (component.channel_key, component.unit)
                   and (previous_plan_id != command.plan_id or candidate.key == component.key)]
        origins = [candidate.key for candidate in previous
                   if (candidate.channel_key, candidate.unit) == (component.channel_key, component.unit)]
        if len(targets) == 1 and (len(origins) == 1 or previous_plan_id == command.plan_id):
            mapped[component.key] = targets[0]

    manuals = tuple(conn.execute(
        'SELECT effective_month,component_key,sources,displaced_sources FROM household_manual_meter_bindings '
        'WHERE household_id=? AND service_id=? AND effective_month>=? AND (? IS NULL OR effective_month<?)',
        (household, service, month, following, following),
    ))
    current = {binding.component_key: binding for binding in measurement_bindings(conn, household, service, month)}
    chosen = {binding.component_key: binding for binding in command.bindings}
    catalogue_id = read_service(conn, household, service).catalog_service_id

    def grouped_components(components):
        if not components or any((item.channel_key or '').count(':') != 2 for item in components):
            return ()
        return meter_requirement_groups(components, catalogue_id)

    old_groups = grouped_components(previous)
    new_groups = grouped_components(destination)
    old_group_by_component = {key: group for group in old_groups for key, _, _, _ in group.components}

    def shape(group):
        return group.resource, frozenset((purpose, unit) for _, _, purpose, unit in group.components)

    old_sources = {
        group.identity: {source for key, _, _, _ in group.components if key in current
                         for source in current[key].sources}
        for group in old_groups
    }
    anchors = {
        group.identity: {old.identity for old in old_groups if any(
            source in old_sources[old.identity]
            for key, _, _, _ in group.components if key in chosen for source in chosen[key].sources
        )} for group in new_groups
    }
    supported_groups = {
        new.identity for new in new_groups if anchors[new.identity] == {new.identity}
        and sum(new.identity in evidence for evidence in anchors.values()) == 1
    }

    def destination_key(key: str) -> str:
        old = old_group_by_component.get(key)
        if key not in mapped:
            raise HouseholdError('Новий тариф не визначає однозначну групу для наявних показників.')
        if old is not None and previous_plan_id != command.plan_id and old.identity not in supported_groups:
            alternatives = {group.identity for group in new_groups
                            if shape(group) == shape(old) and group.identity not in supported_groups}
            if alternatives != {old.identity} or anchors.get(old.identity):
                raise HouseholdError('Новий тариф не визначає однозначну групу для наявних показників.')
        return mapped[key]

    pending = {}
    for old_key, old in current.items():
        target = mapped.get(old_key)
        selected = chosen.get(target) if target is not None else None
        if selected is None:
            for candidate in chosen.values():
                if displaced_replacement_sources(
                    conn, household, service, month, old.sources, replace(candidate, component_key=old_key),
                ).get('sources'):
                    destination_key(old_key)
            continue
        evidence = displaced_replacement_sources(
            conn, household, service, month, old.sources, replace(selected, component_key=old_key),
        )
        if evidence.get('sources'):
            pending[destination_key(old_key)] = evidence
    shifted = []
    for effective, key, raw, displaced in manuals:
        if effective > month:
            shifted.append((household, service, effective, destination_key(key), raw, displaced))
        elif (existing := json.loads(displaced)).get('sources'):
            target = destination_key(key)
            selected = chosen[target]
            selected_streams = {source.stream_id for source in selected.sources}
            evidence = pending.setdefault(target, {'sources': [], 'replacements': []})
            evidence['sources'] = sorted({tuple(term) for term in (*evidence['sources'], *existing['sources'])
                                          if term[0] not in selected_streams})
            evidence['replacements'] = sorted(set(evidence['replacements']) |
                                              (set(existing['replacements']) & selected_streams))
    for key, evidence in pending.items():
        if evidence['sources']:
            shifted.append((household, service, month, key, json.dumps([
                (source.stream_id, source.channel_id, source.unit) for source in chosen[key].sources
            ]), json.dumps(evidence)))

    for owner, raw in conn.execute(
        'SELECT episode_id,final_consumers FROM household_meter_installations '
        'WHERE household_id=? AND removed_month>=? AND (? IS NULL OR removed_month<?) '
        'AND final_consumers IS NOT NULL', (household, month, following, following),
    ).fetchall():
        final = json.loads(raw)
        rewritten = [(consumer, destination_key(key) if consumer == service else key, stream, channel, unit)
                     for consumer, key, stream, channel, unit in final]
        if len(set(rewritten)) != len(rewritten):
            raise HouseholdError('Новий тариф дублює наявні показники лічильника.')
        if any(tuple(unchanged) != changed for unchanged, changed in zip(final, rewritten, strict=True)):
            conn.execute('UPDATE household_meter_installations SET final_consumers=? WHERE episode_id=?',
                         (json.dumps(rewritten), owner))

    conn.execute(
        'DELETE FROM household_manual_meter_bindings '
        'WHERE household_id=? AND service_id=? AND effective_month>=? AND (? IS NULL OR effective_month<?)',
        (household, service, month, following, following),
    )
    conn.executemany(
        'INSERT INTO household_manual_meter_bindings '
        '(household_id,service_id,effective_month,component_key,sources,displaced_sources) VALUES (?,?,?,?,?,?)',
        shifted,
    )


def write_provider_handoff(conn, expected: ServiceConfigurationPreparation) -> HouseholdService:
    command = expected.command
    if not isinstance(command, ServiceChange) or command.dated_handoff is None:
        raise HouseholdError('Dated provider change required')
    household, retiring, month = command.household_id, command.service_id, command.effective_month
    successor = uuid4().hex
    revision = read_service(conn, household, retiring).revision + 1
    conn.execute(
        """INSERT INTO household_services
           SELECT ?,household_id,preset_key,preset_version,coalesce(catalog_service_id,?),title,sort_order,?
           FROM household_services WHERE household_id=? AND service_id=?""",
        (successor, command.catalog_service_id, revision, household, retiring),
    )
    conn.execute(
        """INSERT INTO utility_agreements SELECT ?,household_id,connection_id,'explicit',?
           FROM utility_agreements WHERE household_id=? AND service_id=?""",
        (successor, revision, household, retiring),
    )
    conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?)', (household, successor, month, 1, revision))
    conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,1,'explicit')", (household, successor, month))
    conn.execute(
        'INSERT INTO household_assignments VALUES (?,?,?,?,?,?,?,?,?)',
        (household, successor, month, command.account_id, command.submission_supplier_account_id,
         command.plan_id, command.provider_id, command.billing_method, revision),
    )
    configuration.write_assignment_boundary(conn, household, successor, month, None, command.account_id, command.plan_id)
    configuration.write_measurement_boundary(conn, household, successor, month, command.bindings)
    for table, columns in (
        ('household_assignments', 'effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method,revision'),
        ('household_activity', 'effective_month,active,revision'),
        ('utility_assignment_metadata', 'effective_month,offering_id,account_id,plan_id,origin'),
        ('utility_activity_metadata', 'effective_month,active,origin'),
        ('utility_measurement_bindings', 'component_key,effective_month,role_key,operation,origin'),
        ('household_manual_meter_bindings', 'effective_month,component_key,sources,displaced_sources'),
    ):
        conn.execute(
            f'INSERT INTO {table}(household_id,service_id,{columns}) SELECT household_id,?,{columns} FROM {table} '
            'WHERE household_id=? AND service_id=? AND effective_month>?',
            (successor, household, retiring, month),
        )
    conn.execute(
        'INSERT INTO utility_source_terms SELECT ?,component_key,effective_month,stream_id,channel_id '
        'FROM utility_source_terms WHERE service_id=? AND effective_month>?',
        (successor, retiring, month),
    )
    conn.execute('DELETE FROM utility_source_terms WHERE service_id=? AND effective_month>?', (retiring, month))
    for table in (
        'utility_measurement_bindings', 'utility_assignment_metadata', 'utility_activity_metadata',
        'household_manual_meter_bindings', 'household_assignments', 'household_activity',
    ):
        conn.execute(f'DELETE FROM {table} WHERE household_id=? AND service_id=? AND effective_month>?',
                     (household, retiring, month))
    after = next_month(month)
    conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?)',
                 (household, retiring, after, 0, revision))
    conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,0,'explicit')", (household, retiring, after))
    # A physical final after the switch remains a contribution to the successor.
    # Keep the retiring association because the same meter supplied the handoff.
    for owner, raw in conn.execute(
        'SELECT episode_id,final_consumers FROM household_meter_installations '
        'WHERE household_id=? AND removed_month=? AND removed_on>=? AND final_consumers IS NOT NULL',
        (household, month, command.dated_handoff.isoformat()),
    ).fetchall():
        consumers = tuple(tuple(value) for value in json.loads(raw))
        transferred = tuple(
            (successor, binding.component_key, stream, channel, unit)
            for identity, _, stream, channel, unit in consumers if identity == retiring
            for binding in command.bindings if MeterCapability(stream, channel, unit) in binding.sources
        )
        if transferred:
            conn.execute('UPDATE household_meter_installations SET final_consumers=?,revision=revision+1 WHERE episode_id=?',
                         (json.dumps(tuple(dict.fromkeys(consumers + transferred))), owner))
    conn.execute(
        'INSERT INTO household_provider_handoffs VALUES (?,?,?,?,?)',
        (household, retiring, successor, month, command.dated_handoff.isoformat()),
    )
    for table in ('household_services', 'utility_agreements'):
        conn.execute(f'UPDATE {table} SET revision=revision+1 WHERE household_id=? AND service_id=?',
                     (household, retiring))
    return read_service(conn, household, successor)


def commit_subscription(
    conn: sqlite3.Connection, expected: ServiceConfigurationPreparation, *,
    check_gains: bool, desktop_clock: Callable[[], date] | None,
) -> HouseholdService:
    """Revalidate the preparation on the caller’s write connection."""
    command = expected.command
    if isinstance(command, ServiceChange) and command.dated_handoff is not None:
        raise HouseholdError('Датовану зміну подайте разом із кінцевими показниками')
    if prepare_subscription(conn, command) != expected:
        raise HouseholdConflictError('Service preparation changed')
    household, month = command.household_id, command.effective_month
    today = (desktop_clock or date.today)()
    outstanding = {}
    previous_plan_id = None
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
        outstanding = outstanding_service_intervals(conn, household, identity, today)
        current = resolve_subscription(conn, household, identity, month)
        previous_plan_id = current.assignment.plan_id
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
    physical_change = isinstance(command, ServiceChange) and command.installation_context is not None
    if isinstance(command, ServiceChange) and physical_change:
        transfer_provider_switch_meter_history(conn, command, previous_plan_id)
    else:
        conn.execute(
            'DELETE FROM household_manual_meter_bindings WHERE household_id=? AND service_id=? AND effective_month=?',
            (household, identity, month),
        )
    if assignment_changed:
        retain_displaced_account(conn, household, identity, month, command.account_id)
        conn.execute('''INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method,revision) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,provider_id=excluded.provider_id,billing_method=excluded.billing_method,revision=excluded.revision''', (household, identity, month, command.account_id, command.submission_supplier_account_id, command.plan_id, command.provider_id, command.billing_method, revision))
        configuration.write_assignment_boundary(conn, household, identity, month, None, command.account_id, command.plan_id)
    configuration.write_measurement_boundary(conn, household, identity, month, command.bindings)
    if physical_change:
        enforce_group_contribution_intervals(conn, household, identity, month)
    conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    conn.execute('UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    check_gained_streams(conn, household, identity, prior_use, gain_horizon)
    finish_collection_change(conn, household, prior_collection, earliest)
    assert_outstanding_service_intervals(conn, household, identity, today, outstanding)
    return read_service(conn, household, identity)
