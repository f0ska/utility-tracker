"""Household-owned meter history; no legacy activation/adoption writes."""
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.provider_availability import (
    require_assignment_open,
    source_consumers,
    source_events,
    subscription_cutoffs,
    terminal_month_before_write,
)
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.availability import service_collecting
from adapters.sqlite_households.collection import (
    assert_stream_mutable,
    close_dormant_stream,
    continue_contiguous_stream,
    stream_collecting,
)
from adapters.sqlite_households.plans import read_plan
from adapters.sqlite_households.records import (
    read_histories,
    read_service,
    require_household_status,
    require_revision,
)
from adapters.sqlite_households.resolution import measurement_bindings
from adapters.sqlite_households.saved_state import (
    assert_reactivation_preserves_saved_periods,
    has_saved_charges,
)
from adapters.sqlite_households.stream_ownership import assert_household_stream
from adapters.sqlite_metering import SQLiteMetering
from application.household_storage import (
    HouseholdMeterConfiguration,
    HouseholdMeterCreation,
    HouseholdMeterCreationPreparation,
    HouseholdMeterPreparation,
    HouseholdResumePreparation,
    NamedHouseholdMeterCreation,
    NamedHouseholdMeterCreationPreparation,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    MeterCapability,
    resolve_effective,
    validate_month,
)
from core.metering import (
    ChannelValue,
    MeasurementStream,
    calculate_monthly_consumption,
)
from core.metering_records import StreamSnapshot
from core.service_catalogue import ServiceType


class HouseholdMetering:
    def __init__(self, households: SQLiteHouseholds, clock: Callable[[], date] = date.today):
        self.households = households
        self.clock = clock
        self.meters = SQLiteMetering(households.connection_factory)

    @staticmethod
    def owned(conn: sqlite3.Connection, household_id: str, stream_id: str) -> StreamSnapshot:
        snapshot = SQLiteMetering._load(conn, stream_id)
        if snapshot.stream.household_id != household_id:
            raise HouseholdError('Foreign stream')
        assert_household_stream(conn, household_id, stream_id)
        return snapshot

    def create_stream(self, stream: MeasurementStream) -> StreamSnapshot:
        return self.meters.create_stream(stream)

    @classmethod
    def _streams(cls, conn: sqlite3.Connection, household_id: str) -> tuple[StreamSnapshot, ...]:
        return tuple(cls.owned(conn, household_id, row[0]) for row in conn.execute('SELECT stream_id FROM metering_streams WHERE household_id=? AND (stream_id NOT IN (SELECT stream_id FROM metering_activations) OR stream_id IN (SELECT s.stream_id FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE r.completed=1)) ORDER BY rowid', (household_id,)))

    def list_streams(self, household_id: str) -> tuple[StreamSnapshot, ...]:
        with self.households.transaction() as conn:
            return self._streams(conn, household_id)

    @staticmethod
    def _meter(conn: sqlite3.Connection, snapshot: StreamSnapshot) -> HouseholdMeterConfiguration:
        stream = snapshot.stream
        row = conn.execute('SELECT * FROM utility_meter_metadata WHERE stream_id=?', (stream.stream_id,)).fetchone()
        if row is None:
            capabilities = tuple(MeterCapability(stream.stream_id, c.channel_id, c.unit) for c in stream.channels)
            return HouseholdMeterConfiguration(snapshot, stream.stream_id, None, 'legacy', 0, capabilities)
        if row['household_id'] != stream.household_id or row['origin'] not in ('legacy', 'explicit') or not isinstance(row['revision'], int) or row['revision'] < 0:
            raise HouseholdError('Invalid meter metadata')
        service_type = None
        if row['service_type_id'] is not None:
            record = conn.execute('SELECT * FROM utility_service_types WHERE service_type_id=?', (row['service_type_id'],)).fetchone()
            if record is None:
                raise HouseholdError('Missing meter service type')
            service_type = ServiceType(record['service_type_id'], record['title'], record['measurement_kind'], record['revision'], bool(record['archived']))
        if row['origin'] == 'explicit' and not row['name'].strip():
            raise HouseholdError('Invalid explicit meter identity')
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT stream_id,channel_id,unit FROM utility_meter_capabilities WHERE stream_id=? ORDER BY channel_id', (stream.stream_id,)))
        if {(c.channel_id, c.unit) for c in capabilities} != {(c.channel_id, c.unit) for c in stream.channels}:
            raise HouseholdError('Invalid meter capabilities')
        return HouseholdMeterConfiguration(snapshot, row['name'], service_type, row['origin'], row['revision'], capabilities)

    def list_meters(self, household_id: str) -> tuple[HouseholdMeterConfiguration, ...]:
        with self.households.transaction() as conn:
            return tuple(
                replace(
                    self._meter(conn, snapshot),
                    pending_final=self.households.pending_final_reading(conn, snapshot, include_closed=True),
                )
                for snapshot in self._streams(conn, household_id)
            )

    @staticmethod
    def _named_creation(conn: sqlite3.Connection, command: NamedHouseholdMeterCreation) -> NamedHouseholdMeterCreationPreparation:
        stream = command.stream
        if not configuration.initialized(conn):
            raise HouseholdError('Configuration is not initialized')
        household = conn.execute('SELECT * FROM metering_households WHERE household_id=?', (stream.household_id,)).fetchone()
        if household is None:
            raise HouseholdError('An existing household is required')
        if not command.name.strip() or command.name != command.name.strip():
            raise HouseholdError('A trimmed meter name is required')
        if not isinstance(stream.channels, tuple) or not stream.channels or any(not c.channel_id.strip() or not c.role.strip() or not c.unit.strip() for c in stream.channels):
            raise HouseholdError('Complete immutable registers are required')
        calculate_monthly_consumption(stream, (), '2000-01')
        for table in ('metering_streams', 'metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities'):
            if conn.execute(f'SELECT 1 FROM {table} WHERE stream_id=?', (stream.stream_id,)).fetchone():
                raise HouseholdConflictError('Meter identity is occupied')
        return NamedHouseholdMeterCreationPreparation(command, (('command', command), ('household', *tuple(household))))

    def prepare_named_creation(self, command: NamedHouseholdMeterCreation) -> NamedHouseholdMeterCreationPreparation:
        with self.households.transaction() as conn:
            return self._named_creation(conn, command)

    def commit_named_creation(self, expected: NamedHouseholdMeterCreationPreparation) -> HouseholdMeterConfiguration:
        with self.households.transaction(write=True) as conn:
            if self._named_creation(conn, expected.command) != expected:
                raise HouseholdConflictError('Meter creation preparation changed')
            command = expected.command
            snapshot = self.meters._create_stream(conn, command.stream, sync_legacy=False)
            conn.execute("INSERT INTO utility_meter_metadata VALUES (?,?,NULL,?, 'explicit',0)", (command.stream.stream_id, command.stream.household_id, command.name))
            conn.executemany('INSERT INTO utility_meter_capabilities VALUES (?,?,?)', [(command.stream.stream_id, c.channel_id, c.unit) for c in command.stream.channels])
            return self._meter(conn, snapshot)

    @staticmethod
    def _creation(conn: sqlite3.Connection, command: HouseholdMeterCreation) -> HouseholdMeterCreationPreparation:
        named = NamedHouseholdMeterCreation(command.stream, command.name)
        prepared = HouseholdMetering._named_creation(conn, named)
        return HouseholdMeterCreationPreparation(command, prepared.configuration)

    def prepare_creation(self, command: HouseholdMeterCreation) -> HouseholdMeterCreationPreparation:
        with self.households.transaction() as conn:
            return self._creation(conn, command)

    def commit_creation(self, expected: HouseholdMeterCreationPreparation) -> HouseholdMeterConfiguration:
        with self.households.transaction(write=True) as conn:
            if self._creation(conn, expected.command) != expected:
                raise HouseholdConflictError('Meter creation preparation changed')
            command = expected.command
            snapshot = self.meters._create_stream(conn, command.stream, sync_legacy=False)
            conn.execute("INSERT INTO utility_meter_metadata VALUES (?,?,NULL,?, 'explicit',0)", (command.stream.stream_id, command.stream.household_id, command.name))
            conn.executemany('INSERT INTO utility_meter_capabilities VALUES (?,?,?)', [(command.stream.stream_id, c.channel_id, c.unit) for c in command.stream.channels])
            return self._meter(conn, snapshot)

    collecting = staticmethod(stream_collecting)

    @staticmethod
    def configuration(conn: sqlite3.Connection, household_id: str, stream_id: str) -> tuple[tuple[object, ...], ...]:
        result = []
        for service_id in source_consumers(conn, household_id, stream_id):
            result.append(('service', *tuple(conn.execute('SELECT * FROM household_services WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone())))
            for table in ('household_activity', 'household_assignments', 'household_component_bindings', 'utility_agreements', 'utility_measurement_bindings', 'utility_activity_metadata', 'utility_assignment_metadata'):
                result.extend((table, *tuple(r)) for r in conn.execute(f'SELECT * FROM {table} WHERE household_id=? AND service_id=? ORDER BY 1,2,3', (household_id, service_id)))
            result.extend(('sources', *tuple(r)) for r in conn.execute('SELECT * FROM utility_source_terms WHERE service_id=? ORDER BY 1,2,3,4,5', (service_id,)))
            for (plan_id,) in conn.execute('SELECT DISTINCT plan_id FROM household_assignments WHERE household_id=? AND service_id=? AND plan_id IS NOT NULL ORDER BY plan_id', (household_id, service_id)):
                result.append(('plan', read_plan(conn, plan_id)))
                result.extend(('roles', *tuple(r)) for r in conn.execute('SELECT * FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (plan_id,)))
            result.extend(('provider_cutoff', cutoff) for cutoff in subscription_cutoffs(conn, household_id, service_id))
        return tuple(result)

    def _canonical_collection(self, conn: sqlite3.Connection, household_id: str, stream_id: str, month: str) -> bool:
        for service_id in source_consumers(conn, household_id, stream_id):
            if not service_collecting(conn, household_id, service_id, month):
                continue
            assignment = conn.execute(
                'SELECT billing_method FROM household_assignments WHERE household_id=? AND service_id=? '
                'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
                (household_id, service_id, month),
            ).fetchone()
            if assignment is not None and assignment[0] == 'metered':
                bindings = measurement_bindings(conn, household_id, service_id, month)
                if any(source.stream_id == stream_id for binding in bindings for source in binding.sources):
                    return True
        return False

    def _prepare(self, conn: sqlite3.Connection, household_id: str, stream_id: str, action: str) -> HouseholdMeterPreparation:
        if action not in ('install', 'remove'):
            raise HouseholdError('Unknown meter action')
        require_household_status(conn, household_id, archived=False)
        snapshot = self.owned(conn, household_id, stream_id)
        today = self.clock()
        current = today.strftime('%Y-%m')
        previous = (today.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')
        relevant = next((e for e in snapshot.episodes if e.opening.month <= previous and (e.closing is None or e.closing.month > previous)), None)
        saved = relevant is not None and any(r.month == previous and r.values for r in relevant.readings)
        period = conn.execute('SELECT 1 FROM household_periods WHERE household_id=? AND month=?', (household_id, previous)).fetchone() is not None
        paid = False
        for service_id in source_consumers(conn, household_id, stream_id):
            assignments, history = read_histories(conn, household_id, service_id)
            if not history or previous < history[0].effective_month:
                continue
            sources = measurement_bindings(conn, household_id, service_id, previous)
            if any(source.stream_id == stream_id for b in sources for source in b.sources):
                account = resolve_effective(assignments, household_id, service_id, previous).account_id
                paid = paid or conn.execute('SELECT 1 FROM household_payments WHERE household_id=? AND account_id=? AND effective_month=?', (household_id, account, previous)).fetchone() is not None
        closed = period or (saved if relevant is not None else paid)
        month = current if closed else previous
        if (month == previous
                and (all(e.opening.month == current for e in snapshot.episodes)
                     or (action == 'install' and all(e.closing is not None and e.closing.month < previous
                                                     for e in snapshot.episodes)))
                and not self.collecting(conn, household_id, stream_id, previous)
                and self._canonical_collection(conn, household_id, stream_id, current)):
            month = current
        if action == 'remove':
            terminal = terminal_month_before_write(conn, snapshot, month)
            if terminal is not None:
                raise HouseholdError(f'Спочатку подайте кінцеві показники за {terminal}.')
        if not self.collecting(conn, household_id, stream_id, month):
            raise HouseholdError('Stream is inactive; use lifecycle resumption')
        opened = next((e for e in snapshot.episodes if e.closing is None), None)
        if (action == 'install' and opened is not None) or (action == 'remove' and opened is None):
            raise HouseholdError('Action incompatible with meter state')
        SQLiteMetering._boundary(snapshot, month)
        assert_stream_mutable(conn, household_id, stream_id, month)
        return HouseholdMeterPreparation(household_id, stream_id, action, current, month, snapshot, self.configuration(conn, household_id, stream_id), closed)

    def prepare(self, household_id: str, stream_id: str, action: str) -> HouseholdMeterPreparation:
        with self.households.transaction() as conn:
            return self._prepare(conn, household_id, stream_id, action)

    def commit(self, expected: HouseholdMeterPreparation, values: tuple[ChannelValue, ...]) -> StreamSnapshot:
        with self.households.transaction(write=True) as conn:
            if self._prepare(conn, expected.household_id, expected.stream_id, expected.action) != expected:
                raise HouseholdConflictError('Meter preparation changed')
            snapshot = expected.snapshot
            if expected.action == 'install':
                return self.meters._install(conn, expected.stream_id, uuid4().hex, expected.operation_month, values, snapshot.revision)
            opened = next(e for e in snapshot.episodes if e.closing is None)
            return self.meters._remove(conn, expected.stream_id, opened.episode_id, expected.operation_month, values, snapshot.revision)

    def close_dormant(self, conn: sqlite3.Connection, household_id: str, stream_id: str, final_month: str) -> StreamSnapshot:
        return close_dormant_stream(conn, household_id, stream_id, final_month)

    def _resume_preparation(self, conn: sqlite3.Connection, household_id: str, service_id: str, month: str) -> HouseholdResumePreparation:
        validate_month(month)
        from db_household_migration import assert_cutover
        assert_cutover(conn, household_id, month)
        require_household_status(conn, household_id, archived=False)
        require_assignment_open(conn, household_id, service_id, month)
        service = read_service(conn, household_id, service_id)
        bindings = measurement_bindings(conn, household_id, service_id, month)
        streams = tuple(self.owned(conn, household_id, stream) for stream in sorted({source.stream_id for b in bindings for source in b.sources}))
        configuration = tuple(row for stream in streams for row in self.configuration(conn, household_id, stream.stream.stream_id))
        previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
        required = tuple(snapshot.stream.stream_id for snapshot in streams
                         if not self.collecting(conn, household_id, snapshot.stream.stream_id, previous)
                         and not any(e.closing is None and e.opening.month == month for e in snapshot.episodes))
        return HouseholdResumePreparation(household_id, service_id, month, service.revision, required, streams, configuration)

    def prepare_resume(self, household_id: str, service_id: str, month: str) -> HouseholdResumePreparation:
        with self.households.transaction() as conn:
            return self._resume_preparation(conn, household_id, service_id, month)

    def resume(self, household_id: str, service_id: str, month: str, openings: tuple[tuple[str, tuple[ChannelValue, ...]], ...], *, expected_revision: int):
        expected = self.prepare_resume(household_id, service_id, month)
        if expected.service_revision != expected_revision:
            raise HouseholdConflictError('Service revision changed')
        return self.commit_resume(expected, openings)

    def commit_resume(self, expected: HouseholdResumePreparation, openings: tuple[tuple[str, tuple[ChannelValue, ...]], ...],
                      *, protect_saved_periods: bool = False):
        household_id, service_id, month = expected.household_id, expected.service_id, expected.month
        expected_revision = expected.service_revision
        validate_month(month)
        if len({stream for stream, _ in openings}) != len(openings):
            raise HouseholdError('Duplicate opening stream')
        with self.households.transaction(write=True) as conn:
            if self._resume_preparation(conn, household_id, service_id, month) != expected:
                raise HouseholdConflictError('Resumption preparation changed')
            required_ids = set(expected.required_opening_stream_ids)
            supplied_ids = {stream for stream, _ in openings}
            if required_ids - supplied_ids:
                raise HouseholdError('Complete explicit resumption opening required')
            if supplied_ids - required_ids:
                raise HouseholdError('Unexpected resumption opening')
            service = read_service(conn, household_id, service_id)
            require_revision(service, expected_revision)
            _, history = read_histories(conn, household_id, service_id)
            state = resolve_effective(history, household_id, service_id, month)
            previous_month = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
            if state.active and (previous_month < history[0].effective_month or resolve_effective(history, household_id, service_id, previous_month).active):
                raise HouseholdError('Service is already active')
            following = min((a.effective_month for a in history if a.effective_month > month), default=None)
            if has_saved_charges(conn, household_id, service_id, month, following):
                raise HouseholdError('Resumption affects saved charges')
            if protect_saved_periods and not state.active:
                assert_reactivation_preserves_saved_periods(conn, household_id, service_id, month, following)
            bindings = measurement_bindings(conn, household_id, service_id, month)
            supplied = dict(openings)
            required: set[str] = set()
            # Find the most recent active collection month from event boundaries.
            for stream_id in sorted({source.stream_id for b in bindings for source in b.sources}):
                snapshot = self.owned(conn, household_id, stream_id)
                previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
                if self.collecting(conn, household_id, stream_id, previous):
                    continue_contiguous_stream(conn, snapshot, previous)
                    continue
                events = sorted((event for event in source_events(conn, household_id, stream_id) if event <= month), reverse=True)
                final = next(((date.fromisoformat(event + '-01') - timedelta(days=1)).strftime('%Y-%m') for event in events if self.collecting(conn, household_id, stream_id, (date.fromisoformat(event + '-01') - timedelta(days=1)).strftime('%Y-%m'))), None)
                if final is None:
                    raise HouseholdError('Missing final collection month')
                # Another consumer may already have resumed the shared stream.
                if stream_id not in required_ids:
                    continue
                snapshot = self.close_dormant(conn, household_id, stream_id, final)
                required.add(stream_id)
                if stream_id not in supplied:
                    raise HouseholdError('Complete explicit resumption opening required')
                self.meters._install(conn, stream_id, uuid4().hex, month, supplied[stream_id], snapshot.revision)
            if set(supplied) != required:
                raise HouseholdError('Unexpected resumption opening')
            revision = service.revision + 1
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=1,revision=excluded.revision', (household_id, service_id, month, 1, revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            for stream_id in required:
                conn.execute('UPDATE household_stream_collection SET last_active_month=?,dormant_after_month=NULL,revision=revision+1 WHERE stream_id=?', (month, stream_id))
            configuration.sync_service(conn, household_id, service_id, mutation='activity', effective_month=month)
            return read_service(conn, household_id, service_id)
