"""Read provider cutoffs and raw canonical assignment authority within a caller transaction."""
import sqlite3
from datetime import date, timedelta

from core.households import HouseholdError
from core.metering import MeterEpisode
from core.metering_records import StreamSnapshot
from core.utility_configuration import ProviderCutoff, effective_provider_cutoff


def list_cutoffs(conn: sqlite3.Connection) -> tuple[ProviderCutoff, ...]:
    return tuple(ProviderCutoff(*row) for row in conn.execute('''
        SELECT provider_id,NULL,cutoff_month FROM utility_provider_cutoffs
        UNION ALL SELECT provider_id,catalog_service_id,cutoff_month FROM utility_provider_service_cutoffs
        ORDER BY 1,2
    '''))


def subscription_cutoffs(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[ProviderCutoff, ...]:
    owners = tuple(conn.execute("""
        SELECT DISTINCT a.provider_id,s.catalog_service_id
        FROM household_assignments a JOIN household_services s USING(household_id,service_id)
        JOIN utility_provider_services m ON m.provider_id=a.provider_id AND m.catalog_service_id=s.catalog_service_id
        WHERE a.household_id=? AND a.service_id=? AND a.billing_method IS NOT NULL
    """, (household_id, service_id)))
    return tuple(c for c in list_cutoffs(conn)
                 if any(c.provider_id == provider and c.catalog_service_id in (None, catalog)
                        for provider, catalog in owners))


def assignment_cutoff(conn: sqlite3.Connection, household_id: str, service_id: str,
                      month: str, cutoffs: tuple[ProviderCutoff, ...] | None = None) -> str | None:
    row = conn.execute('''
        SELECT a.billing_method,m.provider_id,m.catalog_service_id
        FROM household_assignments a JOIN household_services s USING(household_id,service_id)
        LEFT JOIN utility_provider_services m ON m.provider_id=a.provider_id AND m.catalog_service_id=s.catalog_service_id
        WHERE a.household_id=? AND a.service_id=? AND a.effective_month<=?
        ORDER BY a.effective_month DESC LIMIT 1
    ''', (household_id, service_id, month)).fetchone()
    if row is None or any(value is None for value in row):
        return None
    return effective_provider_cutoff(list_cutoffs(conn) if cutoffs is None else cutoffs, row[1], row[2])


def require_assignment_open(conn: sqlite3.Connection, household_id: str, service_id: str, month: str) -> None:
    cutoff = assignment_cutoff(conn, household_id, service_id, month)
    if cutoff is not None and month >= cutoff:
        raise HouseholdError(f'Provider service is unavailable from {cutoff}')


def _stream_consumers(conn: sqlite3.Connection, stream_id: str, month: str) -> tuple[tuple[str, str, bool], ...]:
    """Find the effective metered sources for each consumer, even during local inactivity."""
    return tuple(conn.execute("""
        SELECT DISTINCT a.household_id,a.service_id,coalesce((
            SELECT active FROM household_activity x WHERE x.household_id=a.household_id
                AND x.service_id=a.service_id AND x.effective_month<=:month
            ORDER BY x.effective_month DESC LIMIT 1
        ),0)
        FROM metering_streams s JOIN household_assignments a ON a.household_id=s.household_id
        JOIN household_plan_components p ON p.plan_id=a.plan_id AND p.charge_kind='metered'
        WHERE s.stream_id=:stream AND a.effective_month=(
            SELECT max(x.effective_month) FROM household_assignments x
            WHERE x.household_id=a.household_id AND x.service_id=a.service_id AND x.effective_month<=:month
        )
        AND CASE WHEN a.billing_method IS NOT NULL
            OR EXISTS (SELECT 1 FROM utility_agreements g WHERE g.household_id=a.household_id
                       AND g.service_id=a.service_id AND g.origin='explicit')
            OR EXISTS (SELECT 1 FROM utility_measurement_bindings b WHERE b.household_id=a.household_id
                       AND b.service_id=a.service_id AND b.origin='explicit' AND b.effective_month<=:month)
        THEN EXISTS (
            SELECT 1 FROM utility_measurement_bindings b
            JOIN utility_source_terms t USING(service_id,component_key,effective_month)
            WHERE b.household_id=a.household_id AND b.service_id=a.service_id
                AND b.component_key=p.component_key AND t.stream_id=s.stream_id
                AND b.effective_month=(
                    SELECT max(x.effective_month) FROM utility_measurement_bindings x
                    WHERE x.household_id=b.household_id AND x.service_id=b.service_id
                        AND x.component_key=b.component_key AND x.effective_month<=:month
                )
        ) ELSE EXISTS (
            SELECT 1 FROM household_component_bindings b WHERE b.household_id=a.household_id
                AND b.service_id=a.service_id AND b.component_key=p.component_key AND b.stream_id=s.stream_id
        ) END
    """, {'stream': stream_id, 'month': month}))


def _cutoff_schema_present(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='utility_provider_cutoffs'",
    ).fetchone() is not None


def ended_canonical_stream(conn: sqlite3.Connection, stream_id: str, month: str) -> bool:
    if not _cutoff_schema_present(conn):
        return False
    cutoffs = list_cutoffs(conn)
    return bool(cutoffs) and any(
        active and cutoff is not None and month >= cutoff
        for home, service, active in _stream_consumers(conn, stream_id, month)
        for cutoff in (assignment_cutoff(conn, home, service, month, cutoffs),)
    )


def source_consumers(conn: sqlite3.Connection, household_id: str, stream_id: str) -> tuple[str, ...]:
    return tuple(r[0] for r in conn.execute("""
        SELECT service_id FROM household_component_bindings WHERE household_id=? AND stream_id=?
        UNION SELECT b.service_id FROM utility_source_terms t
        JOIN utility_measurement_bindings b USING(service_id,component_key,effective_month)
        WHERE b.household_id=? AND t.stream_id=? ORDER BY service_id
    """, (household_id, stream_id, household_id, stream_id)))


def source_events(conn: sqlite3.Connection, household_id: str, stream_id: str) -> tuple[str, ...]:
    events = set()
    for service in source_consumers(conn, household_id, stream_id):
        for table in ('household_assignments', 'household_activity', 'utility_measurement_bindings'):
            events.update(r[0] for r in conn.execute(
                f'SELECT effective_month FROM {table} WHERE household_id=? AND service_id=?', (household_id, service),
            ))
        events.update(c.cutoff_month for c in subscription_cutoffs(conn, household_id, service))
    events.update(r[0] for r in conn.execute("""
        SELECT s.cutover_month FROM household_migration_streams s
        JOIN household_migration_runs r USING(migration_id)
        WHERE s.household_id=? AND s.stream_id=? AND r.completed=1
    """, (household_id, stream_id)))
    return tuple(sorted(events))


def pending_terminal_month(
    conn: sqlite3.Connection, snapshot: StreamSnapshot, *, provider_gap_only: bool = False,
    closed_episode: MeterEpisode | None = None,
) -> str | None:
    opened = snapshot.episodes[-1] if snapshot.episodes and snapshot.episodes[-1].closing is None else None
    episode = closed_episode if closed_episode is not None else opened
    if episode is None or not _cutoff_schema_present(conn):
        return None
    cutoffs = list_cutoffs(conn)
    if provider_gap_only and not cutoffs:
        return None
    household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
    opening = episode.opening.month
    events = sorted({opening, *(point for point in source_events(conn, household, stream) if point > opening)})
    collecting = set()
    for month in events:
        consumers = {
            (home, service): (active, assignment_cutoff(conn, home, service, month, cutoffs))
            for home, service, active in _stream_consumers(conn, stream, month)
        }
        eligible = {owner for owner, (active, cutoff) in consumers.items()
                    if active and (cutoff is None or month < cutoff)}
        if collecting and not eligible:
            if provider_gap_only and not any(
                cutoff is not None and cutoff <= month and (active or owner in collecting)
                for owner, (active, cutoff) in consumers.items()
            ):
                return None
            return (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]
        collecting = eligible
    return None


def terminal_month_before_write(
    conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, episode_id: str | None = None,
    *, provider_gap_only: bool = False,
) -> str | None:
    if episode_id is not None and (not snapshot.episodes or snapshot.episodes[-1].episode_id != episode_id):
        return None
    terminal = pending_terminal_month(conn, snapshot, provider_gap_only=provider_gap_only)
    return terminal if terminal is not None and month > terminal else None
