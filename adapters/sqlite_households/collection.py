"""Stream collection, terminal readings and saved meter endpoint protection."""
import json
import sqlite3
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from adapters.provider_availability import (
    assignment_cutoff,
    ended_canonical_stream,
    pending_terminal_month,
    source_consumers,
    source_events,
    terminal_month_before_write,
)
from adapters.sqlite_metering import SQLiteMetering
from core.catalog import (
    ChargeKind,
    UtilityDefinition,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    PendingFinalReading,
    ResolvedService,
    next_month,
    validate_month,
)
from core.metering import (
    ChannelValue,
    MeterBoundary,
    MeterEpisode,
    MeteringError,
    MissingEndpoint,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import (
    MeteringStorageError,
    StreamSnapshot,
)
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
)
from core.service_presets import BUILT_IN_PRESETS
from core.services import BillingMode

from .availability import service_collecting
from .installations import episode_owners, physical_installations
from .records import read_histories, read_service
from .resolution import measurement_bindings, resolve_subscription
from .stream_ownership import assert_household_stream


def replacement_snapshot(conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str) -> StreamSnapshot:
    """Include supplemental physical finals in the exact displaced episode."""
    finals = dict(conn.execute(
        'SELECT e.episode_id,i.physical_final FROM household_meter_installations i '
        'JOIN metering_episodes e USING(episode_id) WHERE e.stream_id=? AND i.removed_month=? '
        "AND json_extract(i.physical_final,'$[1]')='replacement-final'",
        (snapshot.stream.stream_id, month),
    ))
    if not finals:
        return snapshot
    episodes = []
    for episode in snapshot.episodes:
        raw = finals.get(episode.episode_id)
        if raw is not None:
            assert episode.closing is not None and episode.closing_values is not None
            _, _, raw_values = json.loads(raw)
            episode = replace(
                episode, closing=MeterBoundary(month, 0),
                closing_values=tuple(ChannelValue(channel, Decimal(value)) for channel, value in raw_values),
                readings=(*episode.readings, MonthlyReading(episode.closing.month, episode.closing_values)),
            )
        episodes.append(episode)
    return replace(snapshot, episodes=tuple(episodes))


@dataclass(frozen=True)
class TerminalSource:
    snapshot: StreamSnapshot
    billing_snapshot: StreamSnapshot
    episode_ids: tuple[str, ...]
    channels: tuple[str, ...]
    missing_endpoints: tuple[MissingEndpoint, ...]
    installation_dates: tuple[tuple[str, str | None, str | None, int | None], ...]
    accounting_close: bool = False
    dated_values: tuple[tuple[str, ChannelValue, str], ...] = ()


@dataclass(frozen=True)
class TerminalSettlement:
    service: ResolvedService
    month: str
    closure_date: date | None
    sources: tuple[TerminalSource, ...]
    saved_charge: tuple[str, str, int, str | None] | None
    covering_month: str | None
    actionable: bool
    agreement_interval: tuple[date, date] | None = None


def terminal_today(desktop_clock: Callable[[], date] | None) -> date:
    current = desktop_clock() if desktop_clock is not None else datetime.now(ZoneInfo('Europe/Kyiv'))
    if isinstance(current, datetime):
        if current.tzinfo is not None:
            current = current.astimezone(ZoneInfo('Europe/Kyiv'))
        return current.date()
    return current


def provider_handoff(conn, household, service, month):
    row = conn.execute(
        'SELECT successor_service_id,switch_date FROM household_provider_handoffs '
        'WHERE household_id=? AND retiring_service_id=? AND month=?',
        (household, service, month),
    ).fetchone()
    return (row[0], date.fromisoformat(row[1])) if row else None


def retiring_handoff_snapshot(conn, snapshot, month, day):
    owners = episode_owners(conn, snapshot)
    episodes = []
    for episode in snapshot.episodes:
        if episode not in period_episodes(snapshot, month):
            if episode.opening.month < month:
                episodes.append(episode)
            continue
        metadata = conn.execute(
            'SELECT installed_on,removed_on FROM household_meter_installations WHERE episode_id=?',
            (owners[episode.episode_id],),
        ).fetchone()
        installed, removed = tuple(metadata) if metadata else (None, None)
        if installed is not None and installed >= day:
            continue
        if removed is not None and removed > day and episode.closing and episode.closing.month == month:
            episode = replace(episode, closing=None, closing_values=None)
        episodes.append(episode)
    return replace(snapshot, episodes=tuple(episodes))


def prepare_terminal_settlement(
    conn: sqlite3.Connection, household: str, service_id: str, month: str,
    today: date, *, closure_date: date | None = None,
    stopping: tuple[str, ...] = (), provider_switch: bool = False,
) -> TerminalSettlement | None:
    """Retain the exact interval evidence on the caller's transaction connection."""
    from db_household_migration import assert_cutover

    validate_month(month)
    link = provider_handoff(conn, household, service_id, month)
    if link is not None:
        if closure_date is not None and closure_date != link[1]:
            return None
        closure_date = link[1]
        provider_switch = True
    if not service_collecting(conn, household, service_id, month, include_retiring=link is not None):
        return None
    resolved = resolve_subscription(conn, household, service_id, month)
    agreement_interval = None
    if provider_switch and closure_date is not None:
        start = max(closure_date.replace(day=1), resolved.service.starts_on or closure_date.replace(day=1))
        agreement_interval = (start, closure_date)
    if resolved.assignment.billing_method != 'metered':
        return None
    saved = conn.execute(
        'SELECT c.assignment_month,c.account_id,c.revision,p.payload FROM household_charges c '
        'LEFT JOIN household_charge_provenance p USING(household_id,month,service_id) '
        'WHERE c.household_id=? AND c.service_id=? AND c.month=?',
        (household, service_id, month),
    ).fetchone()
    saved_charge = (saved[0], saved[1], saved[2], saved[3]) if saved is not None else None
    frozen = json.loads(saved_charge[3]) if saved_charge is not None and saved_charge[3] is not None else {}
    frozen_streams = {
        recorded['stream']['stream_id']: recorded['episodes'] for recorded in frozen.get('streams', ())
    }

    if (closure_date is not None and closure_date.day < monthrange(closure_date.year, closure_date.month)[1]
            and _uses_month_end_observation(frozen, month)):
        raise HouseholdConflictError('Дата завершення передує показникам збереженого нарахування')

    sources = []
    for stream in sorted(set(frozen_streams) or {binding.stream_id for binding in resolved.bindings}):
        snapshot = SQLiteMetering._load(conn, stream)
        assert_household_stream(conn, household, stream)
        billing = replacement_snapshot(conn, snapshot, month)
        if provider_switch and closure_date is not None:
            billing = retiring_handoff_snapshot(conn, billing, month, closure_date.isoformat())
        episodes = period_episodes(billing, month)
        if not episodes:
            continue
        accounting_close = not provider_switch and any(episode.closing is None for episode in episodes) and not stream_collecting(
            conn, household, stream, next_month(month), excluding=stopping,
        )
        channels = tuple(sorted(
            {channel.channel_id for channel in snapshot.stream.channels} if accounting_close else
            {binding.channel_id for binding in resolved.bindings if binding.stream_id == stream}
        ))
        consumption = calculate_monthly_consumption(
            billing.stream, billing.episodes, month, allow_reporting_gaps=True,
        )
        missing = tuple(endpoint for endpoint in consumption.missing_endpoints if endpoint.channel_id in channels)
        dated_values = ()
        if closure_date is not None:
            dated_values = tuple(
                (episode, ChannelValue(channel, Decimal(value)), kind)
                for episode, channel, value, kind in conn.execute(
                    "SELECT DISTINCT json_extract(o.value,'$.episode_id'),json_extract(o.value,'$.channel_id'),"
                    "json_extract(o.value,'$.value'),json_extract(o.value,'$.observation_kind') "
                    "FROM household_terminal_settlements t,"
                    "json_each(t.payload,'$.observations') o WHERE t.household_id=? AND t.closure_date=? "
                    "AND json_extract(o.value,'$.stream_id')=? ORDER BY 1,2,3",
                    (household, closure_date.isoformat(), stream),
                )
                if channel in channels and any(item.episode_id == episode for item in episodes)
            )
        if closure_date is not None and (provider_switch or closure_date.day < monthrange(closure_date.year, closure_date.month)[1]):
            missing = tuple(
                MissingEndpoint(episode.episode_id, channel, month, 'current_month')
                for episode in episodes if episode.closing is None or episode.closing.month != month
                for channel in channels
            )
        already_dated = {(episode, value.channel_id) for episode, value, _ in dated_values}
        missing = tuple(endpoint for endpoint in missing if (endpoint.episode_id, endpoint.channel_id) not in already_dated)
        owners = episode_owners(conn, snapshot)
        contribution_ids = (
            tuple(episode['episode_id'] for episode in frozen_streams[stream]
                  if _episode_intersects_month(
                      episode['opening']['month'],
                      episode['closing']['month'] if episode['closing'] is not None else None, month,
                  ))
            if stream in frozen_streams else tuple(episode.episode_id for episode in episodes)
        )
        dates = []
        for owner in dict.fromkeys(owners[identity] for identity in contribution_ids):
            row = conn.execute(
                'SELECT installed_on,removed_on,removed_month,revision FROM household_meter_installations '
                'WHERE household_id=? AND episode_id=?', (household, owner),
            ).fetchone()
            dates.append((owner, row[0], row[1] if row[2] == month and (not provider_switch or row[1] is None or (closure_date is not None and row[1] <= closure_date.isoformat())) else None, row[3]) if row else (owner, None, None, None))
        sources.append(TerminalSource(
            snapshot, billing, contribution_ids, channels,
            missing,
            tuple(dates), accounting_close, dated_values,
        ))
    if not sources:
        return None
    if provider_switch:
        included = {source.snapshot.stream.stream_id for source in sources}
        if resolved.measurement_bindings is not None:
            bindings = tuple(replace(
                binding, sources=tuple(source for source in binding.sources if source.stream_id in included),
            ) for binding in resolved.measurement_bindings)
        else:
            bindings = None
        resolved = replace(
            resolved, bindings=tuple(binding for binding in resolved.bindings if binding.stream_id in included),
            measurement_bindings=bindings,
        )

    actionable = month < today.isoformat()[:7] if closure_date is None else (
        closure_date.isoformat()[:7] == month and closure_date <= today
        and all(day <= closure_date.isoformat()
                for source in sources for _, installed, removed, _ in source.installation_dates
                for day in (installed, removed) if day is not None)
    )
    if actionable and saved_charge is None:
        try:
            assert_cutover(conn, household, month)
            if any(requires_resumption_opening(conn, source.snapshot, month, (resolved,)) for source in sources):
                raise HouseholdError('Terminal charge requires a resumption opening')
            _validate_terminal_pricing(resolved, month, sources, agreement_interval)
        except (HouseholdError, PeriodCalculationError):
            actionable = False
    if saved_charge is not None and saved_charge[0] != resolved.assignment.effective_month:
        actionable = False
    covering_month = None if saved_charge is not None else _covering_charge_month(
        conn, household, service_id, month, sources,
    )
    return TerminalSettlement(
        resolved, month, closure_date, tuple(sources), saved_charge, covering_month,
        actionable and covering_month is None, agreement_interval,
    )


def _covering_charge_month(
    conn: sqlite3.Connection, household: str, service: str, month: str, sources: list[TerminalSource],
) -> str | None:
    """Recognize a later frozen charge whose measurement already spans this interval."""
    target = {source.snapshot.stream.stream_id: source for source in sources}
    for later, raw in conn.execute(
        'SELECT c.month,p.payload FROM household_charges c '
        'JOIN household_charge_provenance p USING(household_id,month,service_id) '
        'WHERE c.household_id=? AND c.service_id=? AND c.month>? AND c.calculated IS NOT NULL ORDER BY c.month',
        (household, service, month),
    ):
        payload = json.loads(raw)
        bound = {(binding['stream_id'], binding['channel_id']) for binding in payload.get('bindings', ())}
        for stream in payload.get('streams', ()):
            identity = stream['stream']['stream_id']
            source = target.get(identity)
            if source is None:
                continue
            for episode in stream['episodes']:
                closing = episode['closing']
                if (episode['episode_id'] not in source.episode_ids or episode['opening']['month'] > month
                        or (closing is not None and closing['month'] < later)):
                    continue
                later_baselines = {value['channel_id'] for reading in episode['readings']
                                   if month <= reading['month'] < later for value in reading['values']}
                if any((identity, channel) in bound and channel not in later_baselines for channel in source.channels):
                    return later
    return None


def _validate_terminal_pricing(
    resolved: ResolvedService, month: str, sources: list[TerminalSource],
    agreement_interval: tuple[date, date] | None = None,
) -> None:
    if resolved.plan is None:
        raise HouseholdError('Terminal charge requires a tariff plan')
    if {binding.stream_id for binding in resolved.bindings} != {source.snapshot.stream.stream_id for source in sources}:
        raise HouseholdError('Terminal charge requires all measurement sources')
    components = resolved.plan.components
    service = resolved.service
    mode = BillingMode.METERED
    if (resolved.effective_catalog_service_id is None and service.preset_key is not None
            and not resolved.plan.structure_signature.startswith('utility:')):
        mode = BillingMode(BUILT_IN_PRESETS.get(service.preset_key).catalog_mode)
    definition = UtilityDefinition(service.service_id, service.title, mode, components=components)
    quantities = tuple(NamedValue(component.key, Decimal(0)) for component in components
                       if component.kind is ChargeKind.METERED)
    if {quantity.key for quantity in quantities} != {binding.component_key for binding in resolved.bindings}:
        raise HouseholdError('Terminal charge requires every metered component')
    calculate_utility_period(month, definition, UtilityPeriodInput(service.service_id), metered_quantities=quantities,
                             agreement_interval=agreement_interval)


def _uses_month_end_observation(payload: dict[str, Any], month: str) -> bool:
    if 'terminal_date' in payload:
        return False
    bindings = {(binding['stream_id'], binding['channel_id']) for binding in payload.get('bindings', ())}
    return any(
        (saved['stream']['stream_id'], value['channel_id']) in bindings
        for saved in payload.get('streams', ())
        for episode in saved['episodes']
        for reading in episode['readings']
        if reading['month'] == month
        for value in reading['values']
    )


def terminal_boundary(conn: sqlite3.Connection, household: str, service: str, month: str) -> bool:
    if provider_handoff(conn, household, service, month) is not None:
        return True
    if not service_collecting(conn, household, service, month):
        return False
    following = next_month(month)
    if not service_collecting(conn, household, service, following,
                              include_retiring=provider_handoff(conn, household, service, following) is not None):
        return True
    assignments, _ = read_histories(conn, household, service)
    old = next((assignment for assignment in reversed(assignments) if assignment.effective_month <= month), None)
    new = next((assignment for assignment in reversed(assignments) if assignment.effective_month <= following), None)
    return (old is not None and new is not None
            and old.provider_id is not None and new.provider_id is not None
            and old.provider_id != new.provider_id)


def retain_closed_account_months(conn: sqlite3.Connection, today: date) -> None:
    """Preserve effective month-only closures before the configuration can change."""
    candidates = conn.execute(
        "SELECT c.household_id,c.account_id,c.month,c.service_id FROM household_charges c "
        "LEFT JOIN household_charge_provenance p USING(household_id,month,service_id) "
        "WHERE c.billing_method='metered' AND c.month<? "
        "AND (c.billed IS NOT NULL OR c.calculated IS NOT NULL OR EXISTS ("
        "SELECT 1 FROM json_each(p.payload,'$.streams') stream,"
        "json_each(stream.value,'$.episodes') episode "
        "WHERE json_extract(episode.value,'$.opening.month')<=c.month "
        "AND coalesce(json_extract(episode.value,'$.closing.month'),c.month)>=c.month)) "
        "AND NOT EXISTS (SELECT 1 FROM household_closed_account_months m "
        "WHERE m.household_id=c.household_id AND m.account_id=c.account_id AND m.month=c.month)",
        (today.isoformat()[:7],),
    ).fetchall()
    conn.executemany(
        'INSERT OR IGNORE INTO household_closed_account_months VALUES (?,?,?)',
        ((household, account, month) for household, account, month, service in candidates
         if provider_handoff(conn, household, service, month) is None
         and terminal_boundary(conn, household, service, month)),
    )


def closed_account_month(conn: sqlite3.Connection, household: str, account: str, today: date) -> str | None:
    retain_closed_account_months(conn, today)
    return conn.execute(
        'SELECT MAX(month) FROM ('
        'SELECT month FROM household_closed_account_months WHERE household_id=? AND account_id=? '
        'UNION ALL SELECT t.month FROM household_terminal_settlements t '
        'JOIN household_charges c USING(household_id,month,service_id) '
        'WHERE t.household_id=? AND c.account_id=?)',
        (household, account, household, account),
    ).fetchone()[0]


def pending_terminal_settlements(
    conn: sqlite3.Connection, household: str, stream: str, today: date,
) -> tuple[TerminalSettlement, ...]:
    """Project unresolved agreement boundaries independent of the stream's latest episode."""
    result = []
    for service in source_consumers(conn, household, stream):
        assignments, activity = read_histories(conn, household, service)
        events = {state.effective_month for state in activity}
        events.update(assignment.effective_month for assignment in assignments)
        for assignment in assignments:
            cutoff = assignment_cutoff(conn, household, service, assignment.effective_month)
            if cutoff is not None:
                events.add(cutoff)
        events.update(next_month(row[0]) for row in conn.execute(
            'SELECT month FROM household_provider_handoffs WHERE household_id=? AND retiring_service_id=?',
            (household, service),
        ))
        for event in sorted(events - {'0001-01'}):
            month = _previous_month(event)
            if not terminal_boundary(conn, household, service, month):
                continue
            prepared = prepare_terminal_settlement(conn, household, service, month, today)
            if prepared is not None and prepared.saved_charge is None and prepared.covering_month is None and any(
                source.snapshot.stream.stream_id == stream for source in prepared.sources
            ):
                result.append(prepared)
    return tuple(result)


@dataclass(frozen=True)
class ResourceStop:
    service_ids: tuple[str, ...]
    settlements: tuple[TerminalSettlement, ...]


def prepare_resource_stop(
    conn: sqlite3.Connection, household: str, service: str, month: str, today: date,
    *, closure_date: date | None = None,
) -> ResourceStop:
    validate_month(month)
    if not service_collecting(conn, household, service, month, observed_on=closure_date):
        return ResourceStop((), ())
    sources = {(source.stream_id, source.channel_id)
               for binding in measurement_bindings(conn, household, service, month)
               for source in binding.sources}
    candidates = {consumer for stream, _ in sources for consumer in source_consumers(conn, household, stream)}
    affected = tuple(
        consumer for consumer in sorted(candidates | {service})
        if service_collecting(conn, household, consumer, month, observed_on=closure_date)
        and (consumer == service or any(
            (source.stream_id, source.channel_id) in sources
            for binding in measurement_bindings(conn, household, consumer, month)
            for source in binding.sources
        ))
    )
    if closure_date is not None and any(provider_handoff(conn, household, consumer, month) is not None for consumer in affected):
        raise HouseholdError('Припинення обліку зачіпає заплановану зміну постачальника')
    settlements = tuple(
        settlement for consumer in affected
        if (settlement := prepare_terminal_settlement(
            conn, household, consumer, month, today, closure_date=closure_date, stopping=affected,
        )) is not None
    )
    return ResourceStop(affected, settlements)


def outstanding_service_intervals(conn, household: str, service: str, today: date):
    return {
        settlement.month: (
            settlement.service.assignment,
            tuple((source.snapshot.stream.stream_id, source.episode_ids, source.channels)
                  for source in settlement.sources),
        )
        for stream in subscription_streams(conn, household, service)
        for settlement in pending_terminal_settlements(conn, household, stream, today)
        if settlement.service.service.service_id == service and settlement.month < today.isoformat()[:7]
    }


def assert_outstanding_service_intervals(conn, household, service, today, retained):
    if retained and not retained.items() <= outstanding_service_intervals(conn, household, service, today).items():
        raise HouseholdError('Зміна зачіпає незавершений облік попереднього постачальника')


def scheduled_resource_stops(conn, household: str):
    return tuple((service, month, date.fromisoformat(day), scope)
                 for service, month, day, scope in conn.execute(
                     'SELECT service_id,month,closure_date,scope FROM household_resource_stops '
                     'WHERE household_id=? ORDER BY month,service_id', (household,),
                 ))


def resource_stop_scope(services, settlements):
    return json.dumps({
        'services': [(service.service_id, service.revision, account, resumptions)
                     for service, account, resumptions in services],
        'sources': [(terminal.service.service.service_id, [(source.snapshot.stream.stream_id, source.channels)
                   for source in terminal.sources]) for terminal in settlements],
    }, sort_keys=True)


def assert_scheduled_resource_scopes(conn, today: date) -> None:
    for (household,) in conn.execute('SELECT DISTINCT household_id FROM household_resource_stops'):
        for root, month, day, retained in scheduled_resource_stops(conn, household):
            impact = prepare_resource_stop(conn, household, root, month, today, closure_date=day)
            services = []
            for service in impact.service_ids:
                assignments, activities = read_histories(conn, household, service)
                account = next(assignment.account_id for assignment in reversed(assignments) if assignment.effective_month <= month)
                resumptions = tuple(a.effective_month for a in activities if a.active and a.effective_month > next_month(month))
                services.append((read_service(conn, household, service), account, resumptions))
            if resource_stop_scope(services, impact.settlements) != retained:
                raise HouseholdError('Зміна зачіпає заплановане припинення обліку')


def pending_final_readings(
    desktop_clock: Callable[[], date] | None, conn: sqlite3.Connection, snapshot: StreamSnapshot,
    *, include_closed: bool = False, episode_id: str | None = None,
) -> tuple[PendingFinalReading, ...]:
    household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
    today = terminal_today(desktop_clock)
    pending = []
    for root, month, day, scope in scheduled_resource_stops(conn, household):
        if not any(stream == source for _, sources in json.loads(scope)['sources'] for source, _ in sources):
            continue
        impact = prepare_resource_stop(conn, household, root, month, today, closure_date=day)
        for terminal in impact.settlements:
            for source in terminal.sources:
                if source.snapshot.stream.stream_id == stream:
                    pending.extend(PendingFinalReading(
                        household, stream, episode, snapshot.revision, month,
                        all(settlement.actionable for settlement in impact.settlements), root, day, True,
                    ) for episode in source.episode_ids if episode_id in (None, episode))
    for terminal in pending_terminal_settlements(conn, household, stream, today):
        for source in terminal.sources:
            if source.snapshot.stream.stream_id == stream:
                pending.extend(PendingFinalReading(
                    household, stream, episode, snapshot.revision, terminal.month, terminal.actionable,
                    terminal.service.service.service_id,
                    terminal.closure_date,
                ) for episode in source.episode_ids if episode_id in (None, episode))
    legacy = pending_final_reading(desktop_clock, conn, snapshot, include_closed=include_closed, episode_id=episode_id)
    if legacy is not None and not any(
        (item.episode_id, item.month) == (legacy.episode_id, legacy.month) for item in pending
    ):
        pending.append(legacy)
    return tuple(dict.fromkeys(pending))


def pending_final_reading(
    desktop_clock: Callable[[], date] | None, conn: sqlite3.Connection, snapshot: StreamSnapshot, *, include_closed: bool = False,
    episode_id: str | None = None,
) -> PendingFinalReading | None:
    terminal = pending_terminal_month(conn, snapshot)
    pending = None
    if terminal is not None and (episode_id is None or snapshot.episodes[-1].episode_id == episode_id):
        pending = PendingFinalReading(
            snapshot.stream.household_id, snapshot.stream.stream_id, snapshot.episodes[-1].episode_id,
            snapshot.revision, terminal, _final_reading_actionable(desktop_clock, conn, snapshot, terminal),
        )
    if not include_closed or (pending is not None and pending.actionable):
        return pending
    channels = {channel.channel_id for channel in snapshot.stream.channels}
    for episode in reversed(snapshot.episodes):
        if episode_id is not None and episode.episode_id != episode_id:
            continue
        if episode.closing is None or {v.channel_id for v in episode.closing_values or ()} != channels:
            continue
        month = episode.closing.month
        if pending_terminal_month(conn, snapshot, provider_gap_only=True, closed_episode=episode) != month:
            continue
        if _final_reading_actionable(desktop_clock, conn, snapshot, month):
            return PendingFinalReading(
                snapshot.stream.household_id, snapshot.stream.stream_id, episode.episode_id,
                snapshot.revision, month, True,
            )
    return pending


def _final_reading_actionable(desktop_clock: Callable[[], date] | None, conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str) -> bool:
    from db_household_migration import assert_cutover, is_imported_placeholder

    household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
    today = terminal_today(desktop_clock)
    previous_reporting_month = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    if month > previous_reporting_month:
        return False
    if (conn.execute('SELECT 1 FROM household_periods WHERE household_id=? AND month=?', (household, month)).fetchone()
            and not is_imported_placeholder(conn, household, month)):
        return False
    try:
        assert_cutover(conn, household, month)
        services = period_services(conn, household, month)
        if any(service.assignment.billing_method == 'legacy_quantity'
               or (service.plan and any(c.kind == ChargeKind.QUANTITY for c in service.plan.components))
               for service in services):
            return False
        streams = {binding.stream_id for service in services for binding in service.bindings}
        if stream not in streams:
            return False
        installed = set()
        for candidate in streams:
            history = SQLiteMetering._load(conn, candidate)
            if not _final_stream_saveable(conn, history, month, services):
                return False
            if period_episodes(history, month):
                installed.add(candidate)
        for service in services:
            if service.assignment.billing_method == 'monthly_amount':
                continue
            if service.plan is None:
                return False
            if any(binding.stream_id not in installed for binding in service.bindings):
                # Ordinary save records an uncalculated charge when a meter is absent.
                continue
            identity = service.service.service_id
            components = service.plan.components
            mode = BillingMode.METERED
            if service.service.preset_key is not None and not service.plan.structure_signature.startswith('utility:'):
                mode = BillingMode(BUILT_IN_PRESETS.get(service.service.preset_key).catalog_mode)
            definition = UtilityDefinition(identity, service.service.title, mode, components=components)
            # Zero quantities verify tariff coverage without choosing readings for the user.
            calculate_utility_period(month, definition, UtilityPeriodInput(identity), metered_quantities=tuple(
                NamedValue(component.key, Decimal(0)) for component in components if component.kind is ChargeKind.METERED
            ))
        return True
    except (HouseholdError, MeteringStorageError, MeteringError, PeriodCalculationError):
        return False


def requires_legacy_installation(stream_id: str, services: tuple[ResolvedService, ...]) -> bool:
    return any(
        source.stream_id == stream_id
        for service in services
        if service.effective_catalog_service_id is None and service.measurement_bindings is not None
        for binding in service.measurement_bindings
        for source in binding.sources
    )


def requires_resumption_opening(
    conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, services: tuple[ResolvedService, ...],
) -> bool:
    household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
    for service in services:
        if not any(binding.stream_id == stream for binding in service.bindings):
            continue
        consumer = service.service.service_id
        start = None
        for event_month, active in conn.execute(
            'SELECT effective_month,active FROM household_activity WHERE household_id=? AND service_id=? '
            'AND effective_month<=? ORDER BY effective_month DESC', (household, consumer, month),
        ):
            if not active:
                break
            start = event_month
        else:
            # Initial activity has no preceding inactive state.
            continue
        if start is None:
            continue
        if not service_collecting(conn, household, consumer, start):
            continue
        if not any(source.stream_id == stream
                   for binding in measurement_bindings(conn, household, consumer, start)
                   for source in binding.sources):
            continue
        if (not stream_collecting(conn, household, stream, _previous_month(start))
                and not any(start <= episode.opening.month <= month for episode in snapshot.episodes)
                and not first_installation_binding(conn, snapshot, start)):
            return True
    return False


def _final_stream_saveable(
    conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, services: tuple[ResolvedService, ...],
) -> bool:
    household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
    previous = _previous_month(month) if month != '0001-01' else None
    episodes = period_episodes(snapshot, month)
    if not episodes:
        if requires_legacy_installation(stream, services):
            return False
        return not requires_resumption_opening(conn, snapshot, month, services)
    relevant = episodes[-1]
    if (previous is not None and relevant.opening.month < month
            and not stream_collecting(conn, household, stream, previous)
            and not first_installation_binding(conn, snapshot, month)):
        return False
    if terminal_month_before_write(conn, snapshot, month, relevant.episode_id):
        return False
    consumption = calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month, allow_reporting_gaps=True)
    for missing in consumption.missing_endpoints:
        if (terminal_month_before_write(conn, snapshot, missing.month, missing.episode_id)
                or (ended_canonical_stream(conn, stream, missing.month)
                    and not stream_collecting(conn, household, stream, missing.month))):
            return False
        assert_monthly_endpoint_mutable(conn, snapshot, missing.episode_id, missing.month)
        SQLiteMetering._mutable_month(conn, stream, missing.month)
    if (snapshot.episodes and snapshot.episodes[-1].closing is None
            and not stream_collecting(conn, household, stream, next_month(month))):
        if relevant.closing is not None:
            return relevant.closing.month == month and snapshot.episodes[-1].opening.month > month
        SQLiteMetering._mutable_month(conn, stream, month)
        SQLiteMetering._boundary(snapshot, month)
    return True


def period_services(conn: sqlite3.Connection, household_id: str, month: str) -> tuple[ResolvedService, ...]:
    return tuple(
        resolve_subscription(conn, household_id, service_id, month)
        for (service_id,) in conn.execute(
            'SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id',
            (household_id,),
        )
        if service_collecting(conn, household_id, service_id, month)
    )


def assert_monthly_endpoint_mutable(
    conn: sqlite3.Connection, snapshot: StreamSnapshot, episode_id: str, month: str,
    values: tuple[ChannelValue, ...] | None = None,
) -> None:
    episode = next((item for item in snapshot.episodes if item.episode_id == episode_id), None)
    additive_episode = None
    if episode is not None:
        existing = next((reading.values for reading in episode.readings if reading.month == month), ())
        channel_ids = {channel.channel_id for channel in snapshot.stream.channels}
        # The shortcut predicts filling missing channels. A write must also preserve every stored value.
        if channel_ids - {value.channel_id for value in existing} and (
            values is None or set(existing).issubset(values)
        ):
            additive_episode = episode_id
    assert_stream_mutable(
        conn, snapshot.stream.household_id, snapshot.stream.stream_id, month, additive_episode=additive_episode,
    )


def assert_stream_mutable(
    conn: sqlite3.Connection, household_id: str, stream_id: str, month: str,
    *, additive_episode: str | None = None, physical_date: date | None = None,
) -> None:
    from db_household_migration import assert_cutover
    assert_cutover(conn, household_id, month)
    for charge_month, raw in conn.execute(
        'SELECT month,payload FROM household_charge_provenance WHERE household_id=? AND month>=?',
        (household_id, month),
    ):
        payload = json.loads(raw)
        if 'source_kind' in payload:
            continue
        if additive_episode is not None and month == charge_month and 'terminal_date' in payload:
            continue
        interval = payload.get('agreement_interval')
        if (physical_date is not None and interval and 'terminal_date' in payload
                and charge_month == month and physical_date.isoformat() > interval[1]):
            continue
        for saved in payload.get('streams', ()):
            if saved['stream']['stream_id'] != stream_id:
                continue
            if (additive_episode is not None and month < charge_month
                    and _frozen_absence_after(saved, charge_month, additive_episode)):
                continue
            raise HouseholdError('Saved measurement months are immutable')


def subscription_streams(conn, household, service):
    return {row[0] for row in conn.execute(
        'SELECT stream_id FROM household_component_bindings WHERE household_id=? AND service_id=? '
        """UNION SELECT t.stream_id FROM utility_source_terms t WHERE t.service_id=?
        UNION SELECT json_extract(t.value,'$[0]') FROM household_manual_meter_bindings b,json_each(b.sources) t
        WHERE b.household_id=? AND b.service_id=?""",
        (household, service, service, household, service),
    )}


def subscription_collection_before(conn, household, service, month):
    return streams_collection_before(conn, household, subscription_streams(conn, household, service), month)


def streams_collection_before(conn, household, streams, month):
    result = {}
    for stream in sorted(streams):
        snapshot = SQLiteMetering._load(conn, stream)
        if not snapshot.episodes:
            continue
        points = {month, *_stream_cut_points(conn, household, stream)}
        points.update(episode.opening.month for episode in snapshot.episodes)
        result[stream] = (snapshot, {
            point: stream_collecting(conn, household, stream, point)
            for point in sorted(points) if point >= month
        })
    return result


def finish_collection_change(conn, household, before, earliest, *, provider_cutoff=False, desktop_clock: Callable[[], date] | None = None, defer_closure=False):
    ready = []
    for stream, (snapshot, history) in before.items():
        losses = [month for month, collected in history.items()
                  if collected and not stream_collecting(conn, household, stream, month)]
        for episode in snapshot.episodes:
            last_recorded = max(episode.opening.month, *(r.month for r in episode.readings),
                                episode.closing.month if episode.closing else episode.opening.month)
            if any(episode.opening.month <= month <= last_recorded for month in losses):
                raise HouseholdError(f'Change interrupts recorded meter history for {stream}')
            if episode.closing is not None or defer_closure:
                continue
            for gap in losses:
                final = _previous_month(gap)
                if final < episode.opening.month or not stream_collecting(conn, household, stream, final):
                    continue
                if provider_cutoff:
                    try:
                        SQLiteMetering._mutable_month(conn, stream, final)
                    except MeteringStorageError as error:
                        raise HouseholdError(str(error)) from error
                points = sorted(point for point in _stream_cut_points(conn, household, stream)
                                | {episode.opening.month, final} if episode.opening.month <= point < gap)
                collection_start = next(point for point in points if stream_collecting(conn, household, stream, point))
                if (collection_start != episode.opening.month
                        and not first_installation_binding(conn, snapshot, collection_start)):
                    break
                if any(not stream_collecting(conn, household, stream, point)
                       for point in points if point > collection_start):
                    break
                endpoint = next((r for r in episode.readings if r.month == final), None)
                if endpoint and {v.channel_id for v in endpoint.values} == {c.channel_id for c in snapshot.stream.channels}:
                    ready.append((stream, final))
                elif earliest is not None and final < earliest:
                    pending = pending_final_reading(desktop_clock, conn, snapshot) if provider_cutoff else None
                    if pending is None or pending.month != final or not pending.actionable:
                        raise HouseholdError(f'Cannot submit the final meter period for {stream} in {final}')
                break
    for stream, final in ready:
        close_dormant_stream(conn, household, stream, final)


def _stream_cut_points(conn, household, stream):
    events = source_events(conn, household, stream)
    return {*events, *(_previous_month(event) for event in events if event != '0001-01')}


def _active_service_streams(conn, household, service, month):
    _, history = read_histories(conn, household, service)
    if not service_collecting(conn, household, service, month):
        return set()
    return {source.stream_id for binding in measurement_bindings(conn, household, service, month)
            for source in binding.sources}


def service_use_before(conn, household, service, month, bindings):
    assignments, activity = read_histories(conn, household, service)
    service_points = {month, *(item.effective_month for item in (*assignments, *activity))}
    service_points.update(row[0] for row in conn.execute(
        'SELECT effective_month FROM utility_measurement_bindings WHERE household_id=? AND service_id=?',
        (household, service),
    ))
    candidates = subscription_streams(conn, household, service)
    candidates.update(source.stream_id for binding in bindings for source in binding.sources)
    result = {}
    for stream in sorted(candidates):
        snapshot = SQLiteMetering._load(conn, stream)
        points = service_points | _stream_cut_points(conn, household, stream)
        points.update(e.opening.month for e in snapshot.episodes)
        points.update(next_month(e.closing.month) for e in snapshot.episodes if e.closing is not None)
        result[stream] = (snapshot, {
            point: bool(assignments) and stream in _active_service_streams(conn, household, service, point)
            for point in sorted(points) if point >= month
        })
    return result


def check_gained_streams(conn, household, service, before, earliest):
    for stream, (snapshot, uses) in before.items():
        for month, used in uses.items():
            if used or stream not in _active_service_streams(conn, household, service, month):
                continue
            snapshot = SQLiteMetering._load(conn, stream)
            if month != '0001-01':
                previous = _previous_month(month)
                if stream_collecting(conn, household, stream, previous, include_continuation=False):
                    continue_contiguous_stream(conn, snapshot, previous)
                    snapshot = SQLiteMetering._load(conn, stream)
            if earliest is not None and not _can_gain_stream(conn, household, snapshot, month, earliest):
                raise HouseholdError(f'No eligible meter opening for {stream} in {month}; choose another source or month')


def first_installation_binding(conn, snapshot: StreamSnapshot, month: str) -> bool:
    stream = snapshot.stream
    if not snapshot.episodes or not conn.execute(
        'SELECT 1 FROM utility_catalogue_meters WHERE stream_id=? '
        'UNION ALL SELECT 1 FROM household_meter_installations WHERE episode_id=? AND resource_type IS NOT NULL',
        (stream.stream_id, snapshot.episodes[0].episode_id),
    ).fetchone():
        return False
    return not any(
        stream_collecting(conn, stream.household_id, stream.stream_id, event)
        for event in source_events(conn, stream.household_id, stream.stream_id)
        if snapshot.episodes[0].opening.month <= event < month
    )


def _can_gain_stream(conn, household, snapshot, month, earliest):
    stream = snapshot.stream.stream_id
    collecting_before = month != '0001-01' and stream_collecting(conn, household, stream, _previous_month(month))
    if any(e.opening.month <= month and (e.closing is None or e.closing.month >= month)
           and (e.opening.month == month or collecting_before or first_installation_binding(conn, snapshot, month)) for e in snapshot.episodes):
        return True
    if month < earliest or any(e.opening.month > month or (e.closing and e.closing.month > month)
                               or any(r.month > month for r in e.readings) for e in snapshot.episodes):
        return False
    opened = next((e for e in snapshot.episodes if e.closing is None), None)
    if opened is None:
        return True
    # The existing open episode must end at the first gap after its opening.
    gaps = sorted(point for point in _stream_cut_points(conn, household, stream) | {month}
                  if opened.opening.month <= point <= month
                  and not stream_collecting(conn, household, stream, point))
    if not gaps:
        return False
    final = _previous_month(gaps[0])
    return final >= max(earliest, opened.opening.month) and stream_collecting(conn, household, stream, final)


def _episode_intersects_month(opening: str, closing: str | None, month: str) -> bool:
    return opening <= month and (closing is None or closing >= month)


def period_episodes(snapshot: StreamSnapshot, month: str) -> tuple[MeterEpisode, ...]:
    return tuple(episode for episode in snapshot.episodes if _episode_intersects_month(
        episode.opening.month, episode.closing.month if episode.closing else None, month,
    ))


def _frozen_absence_after(saved: dict[str, Any], month: str, episode_id: str) -> bool:
    closed_target = False
    seen = set()
    try:
        for episode in saved['episodes']:
            identity = episode['episode_id']
            if not isinstance(identity, str) or not identity or identity in seen:
                return False
            seen.add(identity)
            opening = episode['opening']['month']
            closing = None if episode['closing'] is None else validate_month(episode['closing']['month'])
            validate_month(opening)
            if closing is not None and closing < opening:
                return False
            if _episode_intersects_month(opening, closing, month):
                return False
            if identity == episode_id and closing is not None and closing < month:
                closed_target = True
    except (KeyError, TypeError, HouseholdError):
        return False
    return closed_target


def _previous_month(month: str) -> str:
    return (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]


def stream_collecting(conn: sqlite3.Connection, household_id: str, stream_id: str, month: str,
                      *, include_continuation: bool = True, excluding: tuple[str, ...] = ()) -> bool:
    validate_month(month)
    migrated = conn.execute('SELECT s.cutover_month FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.household_id=? AND s.stream_id=? AND r.completed=1', (household_id, stream_id)).fetchone()
    if include_continuation and migrated and migrated[0] != '0001-01' and month == _previous_month(migrated[0]):
        # The imported continuation owns the boundary preceding new activity.
        return True
    for service_id in source_consumers(conn, household_id, stream_id):
        if service_id not in excluding and service_collecting(conn, household_id, service_id, month):
            if any(source.stream_id == stream_id for b in measurement_bindings(conn, household_id, service_id, month) for source in b.sources):
                return True
    return False


def displaced_replacement_sources(conn, household, service, month, old, binding):
    if not service_collecting(conn, household, service, month):
        return {}
    old_streams = {source.stream_id for source in old}
    selected = {source.stream_id for source in binding.sources}
    row = conn.execute(
        'SELECT displaced_sources FROM household_manual_meter_bindings WHERE '
        'household_id=? AND service_id=? AND effective_month=? AND component_key=?',
        (household, service, month, binding.component_key),
    ).fetchone()
    evidence = json.loads(row[0]) if row else {}
    previous_replacements = set(evidence.get('replacements', ()))
    new_installations = set()
    for stream in selected - (old_streams - previous_replacements):
        snapshot = SQLiteMetering._load(conn, stream)
        owners = episode_owners(conn, snapshot)
        if not snapshot.episodes:
            continue
        newest = snapshot.episodes[-1]
        owner = owners[newest.episode_id]
        if (newest.opening.month == month and tuple(owners.values()).count(owner) == 1
                and physical_installations(conn, snapshot, month)):
            new_installations.add(stream)
    if not new_installations:
        return {}
    displaced = {tuple(term) for term in evidence.get('sources', ())}
    for source in old:
        if source.stream_id in selected:
            continue
        snapshot = SQLiteMetering._load(conn, source.stream_id)
        episode = snapshot.episodes[-1] if snapshot.episodes else None
        if (episode is None or episode.opening.month > month or episode.closing is not None
                or not stream_collecting(conn, household, source.stream_id, month)):
            continue
        if episode.opening.month < month:
            previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]
            if not stream_collecting(conn, household, source.stream_id, previous):
                continue
        displaced.add((source.stream_id, source.channel_id, source.unit))
    return {
        'replacements': sorted(new_installations),
        'sources': sorted(term for term in displaced if term[0] not in selected),
    }

def continue_contiguous_stream(conn: sqlite3.Connection, snapshot: StreamSnapshot, previous: str) -> None:
    dormant = conn.execute('SELECT dormant_after_month FROM household_stream_collection WHERE stream_id=?', (snapshot.stream.stream_id,)).fetchone()
    if dormant is None or dormant[0] != previous:
        return
    episode = snapshot.episodes[-1] if snapshot.episodes else None
    if episode is None or episode.closing is None or episode.closing.month != previous:
        return
    if {v.channel_id for v in episode.closing_values or ()} != {c.channel_id for c in snapshot.stream.channels}:
        return
    SQLiteMetering._mutable_month(conn, snapshot.stream.stream_id, previous)
    terminal = tuple(conn.execute(
        "SELECT json_extract(o.value,'$.channel_id'),json_extract(o.value,'$.ordinary_value') "
        "FROM household_terminal_settlements t,json_each(t.payload,'$.observations') o "
        "WHERE t.household_id=? AND t.month=? AND json_extract(o.value,'$.stream_id')=? "
        "AND json_extract(o.value,'$.episode_id')=? AND json_extract(o.value,'$.accounting_close')",
        (snapshot.stream.household_id, previous, snapshot.stream.stream_id, episode.episode_id),
    ))
    values = tuple(ChannelValue(channel, Decimal(value)) for channel, value in dict(terminal).items()
                   if value is not None) if terminal else episode.closing_values or ()
    readings = episode.readings + ((MonthlyReading(previous, values),) if values else ())
    continued = replace(episode, closing=None, closing_values=None, readings=readings)
    candidate = SQLiteMetering._candidate(snapshot, snapshot.episodes[:-1] + (continued,), previous)
    conn.execute("DELETE FROM metering_episode_values WHERE episode_id=? AND kind='closing'", (episode.episode_id,))
    conn.execute('UPDATE metering_episodes SET closing_month=NULL,closing_sequence=NULL WHERE episode_id=?', (episode.episode_id,))
    if values:
        conn.execute('INSERT INTO metering_reading_months VALUES (?,?)', (episode.episode_id, previous))
        SQLiteMetering._write_values(conn, continued, 'monthly', previous, values)
    SQLiteMetering._advance(conn, candidate)
    conn.execute('UPDATE household_stream_collection SET dormant_after_month=NULL,revision=revision+1 WHERE stream_id=?', (snapshot.stream.stream_id,))


def close_dormant_stream(
    conn: sqlite3.Connection, household_id: str, stream_id: str, final_month: str,
    *, final_values: tuple[ChannelValue, ...] | None = None, observed_on: str | None = None,
) -> StreamSnapshot:
    """Shared SQL mechanism for lifecycle and period transaction owners."""
    snapshot = SQLiteMetering._load(conn, stream_id)
    if snapshot.stream.household_id != household_id:
        raise HouseholdError('Foreign stream')
    assert_household_stream(conn, household_id, stream_id)
    if stream_collecting(conn, household_id, stream_id, next_month(final_month)):
        return snapshot
    opened = next((e for e in snapshot.episodes if e.closing is None), None)
    if opened is None:
        return snapshot
    reading = next((r for r in opened.readings if r.month == final_month), None)
    values = final_values if final_values is not None else (reading.values if reading is not None else ())
    if {v.channel_id for v in values} != {c.channel_id for c in snapshot.stream.channels}:
        raise HouseholdError('Final active endpoints required before resumption')
    meters = SQLiteMetering()
    snapshot = meters._remove(conn, stream_id, opened.episode_id, final_month, values, snapshot.revision, observed_on=observed_on)
    conn.execute('INSERT INTO household_stream_collection(stream_id,household_id,last_active_month,dormant_after_month) VALUES (?,?,?,?) ON CONFLICT(stream_id) DO UPDATE SET last_active_month=excluded.last_active_month,dormant_after_month=excluded.dormant_after_month,revision=revision+1', (stream_id, household_id, final_month, final_month))
    return snapshot
