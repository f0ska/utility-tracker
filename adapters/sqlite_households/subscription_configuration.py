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
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    PhysicalMeter,
    assert_service_method_compatible,
    meter_group_options,
    meter_requirement_groups,
    next_month,
    physical_binding_operation,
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
from .installations import catalogue_meter_service, physical_installations
from .plans import requirement_plan, service_tariff_plan
from .records import (
    identity_rows,
    read_service,
    require_household_status,
    required_name,
    retain_displaced_account,
)
from .reporting_month import earliest_desktop_month
from .resolution import (
    applicable_measurement_bindings,
    binding_semantics,
    enforce_group_contribution_intervals,
    measurement_bindings,
    plan_catalog_service_id,
    reject_removed_meter_sources,
    resolve_subscription,
    validate_measurement_sources,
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
    if plan is None and command.bindings:
        raise HouseholdError('Measurement bindings require a tariff')
    if plan is not None:
        command = replace(command, bindings=validate_measurement_sources(
            conn, household, plan, command.bindings, catalog_id,
        ))
    for b in command.bindings:
        for source in b.sources:
            assert_household_stream(conn, household, source.stream_id)
    handoff = command.dated_handoff if isinstance(command, ServiceChange) else None
    configured = measurement_bindings(conn, household, service.service_id, month) if service is not None else ()
    retained = {(binding.component_key, source) for binding in configured for source in binding.sources}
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
    state.append(identity_rows(conn, 'utility_catalogue_meters', 'stream_id', streams))
    if plan is not None and command.bindings:
        meters = tuple(meter for snapshot in snapshots for meter in physical_installations(conn, snapshot, month))
        meters += tuple(PhysicalMeter(
            snapshot.stream.stream_id, catalogue_meter_service(conn, snapshot.stream.stream_id),
            tuple((channel.role, MeterCapability(snapshot.stream.stream_id, channel.channel_id, '—'))
                  for channel in snapshot.stream.channels),
        ) for snapshot in snapshots if not snapshot.episodes and command.installation_context is None)
        previous = applicable_measurement_bindings(conn, household, service.service_id, month) if service is not None else ()
        retained_configuration = (
            command.installation_context is None
            and binding_semantics(command.bindings) == binding_semantics(configured)
        )
        if handoff is not None or retained_configuration:
            # Closed registers may remain configured without becoming selectable stock.
            retained_streams = {
                source.stream_id for binding in (previous if handoff is not None else configured)
                for source in binding.sources
            }
            meters += tuple(PhysicalMeter(
                snapshot.stream.stream_id, catalogue_meter_service(conn, snapshot.stream.stream_id),
                tuple((channel.role, MeterCapability(snapshot.stream.stream_id, channel.channel_id, '—'))
                      for channel in snapshot.stream.channels),
            ) for snapshot in snapshots if snapshot.stream.stream_id in retained_streams)
        bindings = {binding.component_key: binding for binding in command.bindings}
        used = set()
        for group, options in meter_group_options(plan, meters, previous):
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
                                           previous_plan_id: str | None, *,
                                           successor: str | None = None) -> None:
    household, service, month = command.household_id, command.service_id, command.effective_month
    following = conn.execute(
        'SELECT min(effective_month) FROM household_assignments '
        'WHERE household_id=? AND service_id=? AND effective_month>?', (household, service, month),
    ).fetchone()[0]
    old_plan = requirement_plan(conn, previous_plan_id) if previous_plan_id else None
    new_plan = requirement_plan(conn, command.plan_id) if command.plan_id else None
    catalog_service_id = read_service(conn, household, service).catalog_service_id
    old_owner = plan_catalog_service_id(conn, previous_plan_id, catalog_service_id)
    new_owner = plan_catalog_service_id(conn, command.plan_id, catalog_service_id)
    old_groups = meter_requirement_groups(old_plan.components, old_owner) if old_plan and old_owner else ()
    new_groups = meter_requirement_groups(new_plan.components, new_owner) if new_plan and new_owner else ()
    if not old_groups or not new_groups:
        return
    manuals = tuple(conn.execute(
        'SELECT effective_month,component_key,sources,displaced_sources FROM household_manual_meter_bindings '
        'WHERE household_id=? AND service_id=? AND effective_month>=? AND (? IS NULL OR effective_month<?)',
        (household, service, month, following, following),
    ))
    current = {binding.component_key: binding for binding in applicable_measurement_bindings(conn, household, service, month)}
    chosen = {binding.component_key: binding for binding in command.bindings}
    finals = []
    for owner, raw, removed_month, removed_on in conn.execute(
        'SELECT episode_id,final_consumers,removed_month,removed_on FROM household_meter_installations '
        'WHERE household_id=? AND removed_month>=? AND (? IS NULL OR removed_month<?) '
        'AND final_consumers IS NOT NULL', (household, month, following, following),
    ):
        final = list(map(tuple, json.loads(raw)))
        if not any(value[0] == service for value in final):
            continue
        if successor is not None and removed_month == month and (
            command.dated_handoff is None
            or (removed_on or month + '-32') < command.dated_handoff.isoformat()
        ):
            continue
        finals.append((owner, final, removed_month))

    def ambiguous():
        return HouseholdError('Новий тариф не визначає однозначну групу для наявних показників.')

    def streams(group, bindings):
        return {source.stream_id for key, _, _, _ in group.components if key in bindings
                for source in bindings[key].sources}

    def count(group):
        return len({number for _, _, number, _ in group.components})

    old_streams = {old.identity: streams(old, current) for old in old_groups}
    for effective, key, _, displaced in manuals:
        if effective != month:
            continue
        group = next((old for old in old_groups if any(key == item[0] for item in old.components)), None)
        if group is not None:
            old_streams[group.identity].update(term[0] for term in json.loads(displaced).get('sources', ()))
    for _, final, removed_month in finals:
        if removed_month != month:
            continue
        for identity, key, stream, _, _ in final:
            if identity == service:
                group = next((old for old in old_groups if any(key == item[0] for item in old.components)), None)
                if group is not None:
                    old_streams[group.identity].add(stream)

    dated = tuple(conn.execute(
        'SELECT b.effective_month,b.component_key,b.operation,t.stream_id,t.channel_id '
        'FROM utility_measurement_bindings b JOIN utility_source_terms t '
        'USING(service_id,component_key,effective_month) '
        'WHERE b.household_id=? AND b.service_id=? AND b.effective_month>? '
        'AND (? IS NULL OR b.effective_month<?)', (household, service, month, following, following),
    ))
    has_pending_manual = any(
        effective > month or json.loads(displaced).get('sources')
        for effective, _, _, displaced in manuals
    )
    if not (finals or dated or has_pending_manual) and not any(
        displaced_replacement_sources(
            conn, household, service, month, old.sources, replace(candidate, component_key=old_key),
        ).get('sources')
        for old_key, old in current.items() for candidate in chosen.values()
    ):
        if successor is None:
            conn.execute(
                'DELETE FROM household_manual_meter_bindings WHERE household_id=? AND service_id=? AND effective_month=?',
                (household, service, month),
            )
        return

    correspondence = {}
    used = set()
    old_ids = {group.identity for group in old_groups}
    new_ids = {group.identity for group in new_groups}
    for new in new_groups:
        selected = streams(new, chosen)
        anchors = [old for old in old_groups if selected.intersection(old_streams[old.identity])]
        if len(anchors) > 1:
            raise ambiguous()
        if not anchors:
            continue
        old = anchors[0]
        if (count(old) != count(new) or old.identity in correspondence
                or (old.identity != new.identity and
                    (old.identity in new_ids or new.identity in old_ids))):
            raise ambiguous()
        correspondence[old.identity] = new
        used.add(new.identity)
    if previous_plan_id == command.plan_id:
        for new in new_groups:
            correspondence.setdefault(new.identity, new)
            used.add(new.identity)
    for old in old_groups:
        if old.identity in correspondence:
            continue
        alternatives = [new for new in new_groups if count(new) == count(old) and new.identity not in used]
        origins = [group for group in old_groups if count(group) == count(old)
                   and group.identity not in correspondence]
        if len(alternatives) == len(origins) == 1:
            new = alternatives[0]
            if old.identity != new.identity and (old.identity in new_ids or new.identity in old_ids):
                raise ambiguous()
            correspondence[old.identity] = new
            used.add(new.identity)

    mapped = {
        key: tuple(candidate for candidate, _, ordinal, _ in correspondence[old.identity].components
                   if ordinal == number)
        for old in old_groups if old.identity in correspondence
        for key, _, number, _ in old.components
    }

    def destinations(key):
        if key not in mapped:
            raise ambiguous()
        return mapped[key]

    pending = {}
    shifted = {}
    for old_key, old in current.items():
        targets = mapped.get(old_key)
        if targets is None:
            if any(displaced_replacement_sources(
                conn, household, service, month, old.sources, replace(candidate, component_key=old_key),
            ).get('sources') for candidate in chosen.values()):
                raise ambiguous()
            continue
        for target in targets:
            evidence = displaced_replacement_sources(
                conn, household, service, month, old.sources, replace(chosen[target], component_key=old_key),
            )
            if evidence.get('sources'):
                collected = pending.setdefault(target, {'sources': set(), 'replacements': set()})
                collected['sources'].update(tuple(term) for term in evidence['sources'])
                collected['replacements'].update(evidence['replacements'])
    for effective, key, raw, displaced in manuals:
        existing = json.loads(displaced)
        if effective > month:
            for target in destinations(key):
                evidence = shifted.setdefault((effective, target), {'selected': set(), 'sources': set(), 'replacements': set()})
                evidence['selected'].update(tuple(term) for term in json.loads(raw))
                evidence['sources'].update(tuple(term) for term in existing.get('sources', ()))
                evidence['replacements'].update(existing.get('replacements', ()))
        elif existing.get('sources'):
            for target in destinations(key):
                selected_streams = {source.stream_id for source in chosen[target].sources}
                collected = pending.setdefault(target, {'sources': set(), 'replacements': set()})
                collected['sources'].update(tuple(term) for term in existing['sources'] if term[0] not in selected_streams)
                collected['replacements'].update(set(existing['replacements']) & selected_streams)
    for key, evidence in pending.items():
        if evidence['sources']:
            shifted[month, key] = {**evidence, 'selected': {
                (source.stream_id, source.channel_id, source.unit) for source in chosen[key].sources
            }}
    for owner, final, removed_month in finals:
        if successor is None:
            kept = [value for value in final if value[0] != service]
        elif removed_month == month:
            kept = final
        else:
            kept = [value for value in final if value[0] != service]
        rewritten = list(dict.fromkeys((*kept, *(
            (successor or service, target, stream, channel, unit)
            for consumer, key, stream, channel, unit in final if consumer == service
            for target in destinations(key)
        ))))
        if final != rewritten:
            conn.execute('UPDATE household_meter_installations SET final_consumers=?,revision=revision+1 WHERE episode_id=?',
                         (json.dumps(rewritten), owner))

    new_roles = {key: role for group in new_groups for key, role, _, _ in group.components}
    dated_sources = {}
    sums = set()
    for effective, key, operation, stream, channel in dated:
        for target in destinations(key):
            dated_sources.setdefault((effective, target), set()).add(MeterCapability(stream, channel, '—'))
            if operation == 'SUM':
                sums.add((effective, target))
    for effective, key in {(row[0], row[1]) for row in dated}:
        conn.execute('DELETE FROM utility_source_terms WHERE service_id=? AND component_key=? AND effective_month=?',
                     (service, key, effective))
        conn.execute('DELETE FROM utility_measurement_bindings WHERE service_id=? AND component_key=? AND effective_month=?',
                     (service, key, effective))
    for (effective, key), sources in dated_sources.items():
        binding = MeasurementBinding(successor or service, key, new_roles[key], effective,
                                     tuple(sorted(sources, key=lambda source: (source.stream_id, source.channel_id))),
                                     'SUM' if len(sources) > 1 or (effective, key) in sums else 'single')
        configuration.write_measurement_boundary(conn, household, successor or service, effective, (binding,))

    comparison = '>' if successor else '>='
    conn.execute(
        'DELETE FROM household_manual_meter_bindings '
        f'WHERE household_id=? AND service_id=? AND effective_month{comparison}? AND (? IS NULL OR effective_month<?)',
        (household, service, month, following, following),
    )
    conn.executemany(
        'INSERT INTO household_manual_meter_bindings '
        '(household_id,service_id,effective_month,component_key,sources,displaced_sources) VALUES (?,?,?,?,?,?)',
        ((household, successor or service, effective, key, json.dumps(sorted(evidence['selected'])),
          json.dumps({name: sorted(evidence[name]) for name in ('sources', 'replacements')}))
         for (effective, key), evidence in shifted.items()),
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
    previous_plan = resolve_subscription(conn, household, retiring, month).assignment.plan_id
    transfer_provider_switch_meter_history(conn, command, previous_plan, successor=successor)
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
    conn.execute(
        'INSERT INTO household_provider_handoffs VALUES (?,?,?,?,?)',
        (household, retiring, successor, month, command.dated_handoff.isoformat()),
    )
    for table in ('household_services', 'utility_agreements'):
        conn.execute(f'UPDATE {table} SET revision=revision+1 WHERE household_id=? AND service_id=?',
                     (household, retiring))
    enforce_group_contribution_intervals(conn, household, successor, month)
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
    saved_configurations = {}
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
        saved_configurations = {
            saved: _canonical_semantics(resolve_subscription(conn, household, identity, saved))
            for saved in saved_months(conn, household, month)
        }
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
    physical_change = isinstance(command, ServiceChange)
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
    if any(_canonical_semantics(resolve_subscription(conn, household, identity, saved)) != semantics
           for saved, semantics in saved_configurations.items()):
        raise HouseholdError('Configuration change affects saved month')
    conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    conn.execute('UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
    check_gained_streams(conn, household, identity, prior_use, gain_horizon)
    finish_collection_change(conn, household, prior_collection, earliest)
    assert_outstanding_service_intervals(conn, household, identity, today, outstanding)
    return read_service(conn, household, identity)
