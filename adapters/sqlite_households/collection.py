"""Stream collection, terminal readings and saved meter endpoint protection."""
import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from adapters.provider_availability import (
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
    HouseholdError,
    PendingFinalReading,
    ResolvedService,
    next_month,
    validate_month,
)
from core.metering import (
    ChannelValue,
    MeterEpisode,
    MeteringError,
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
from .records import read_histories
from .resolution import measurement_bindings, resolve_subscription
from .stream_ownership import assert_household_stream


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
    today = (desktop_clock or date.today)()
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
        if service.service.catalog_service_id is None and service.measurement_bindings is not None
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
    consumption = calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)
    for missing in consumption.missing_endpoints:
        if (missing.month not in (month, previous)
                or terminal_month_before_write(conn, snapshot, missing.month, missing.episode_id)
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
    *, additive_episode: str | None = None,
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


def finish_collection_change(conn, household, before, earliest, *, provider_cutoff=False, desktop_clock: Callable[[], date] | None = None):
    ready = []
    for stream, (snapshot, history) in before.items():
        losses = [month for month, collected in history.items()
                  if collected and not stream_collecting(conn, household, stream, month)]
        for episode in snapshot.episodes:
            last_recorded = max(episode.opening.month, *(r.month for r in episode.readings),
                                episode.closing.month if episode.closing else episode.opening.month)
            if any(episode.opening.month <= month <= last_recorded for month in losses):
                raise HouseholdError(f'Change interrupts recorded meter history for {stream}')
            if episode.closing is not None:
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
        'SELECT 1 FROM household_meter_installations WHERE episode_id=? AND resource_type IS NOT NULL',
        (snapshot.episodes[0].episode_id,),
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
                      *, include_continuation: bool = True) -> bool:
    validate_month(month)
    migrated = conn.execute('SELECT s.cutover_month FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.household_id=? AND s.stream_id=? AND r.completed=1', (household_id, stream_id)).fetchone()
    if include_continuation and migrated and migrated[0] != '0001-01' and month == _previous_month(migrated[0]):
        # The imported continuation owns the boundary preceding new activity.
        return True
    for service_id in source_consumers(conn, household_id, stream_id):
        if service_collecting(conn, household_id, service_id, month):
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
    readings = episode.readings + (MonthlyReading(previous, episode.closing_values or ()),)
    continued = replace(episode, closing=None, closing_values=None, readings=readings)
    candidate = SQLiteMetering._candidate(snapshot, snapshot.episodes[:-1] + (continued,), previous)
    conn.execute("DELETE FROM metering_episode_values WHERE episode_id=? AND kind='closing'", (episode.episode_id,))
    conn.execute('UPDATE metering_episodes SET closing_month=NULL,closing_sequence=NULL WHERE episode_id=?', (episode.episode_id,))
    conn.execute('INSERT INTO metering_reading_months VALUES (?,?)', (episode.episode_id, previous))
    SQLiteMetering._write_values(conn, continued, 'monthly', previous, episode.closing_values or ())
    SQLiteMetering._advance(conn, candidate)
    conn.execute('UPDATE household_stream_collection SET dormant_after_month=NULL,revision=revision+1 WHERE stream_id=?', (snapshot.stream.stream_id,))


def close_dormant_stream(conn: sqlite3.Connection, household_id: str, stream_id: str, final_month: str) -> StreamSnapshot:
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
    if reading is None or {v.channel_id for v in reading.values} != {c.channel_id for c in snapshot.stream.channels}:
        raise HouseholdError('Final active endpoints required before resumption')
    meters = SQLiteMetering()
    snapshot = meters._remove(conn, stream_id, opened.episode_id, final_month, reading.values, snapshot.revision)
    conn.execute('INSERT INTO household_stream_collection(stream_id,household_id,last_active_month,dormant_after_month) VALUES (?,?,?,?) ON CONFLICT(stream_id) DO UPDATE SET last_active_month=excluded.last_active_month,dormant_after_month=excluded.dormant_after_month,revision=revision+1', (stream_id, household_id, final_month, final_month))
    return snapshot
