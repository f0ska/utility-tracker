"""Household-owned meter history; no legacy activation/adoption writes."""
import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.household_ledger import assert_reading_financially_mutable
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
    assert_monthly_endpoint_mutable,
    assert_stream_mutable,
    check_gained_streams,
    close_dormant_stream,
    continue_contiguous_stream,
    displaced_replacement_sources,
    finish_collection_change,
    pending_final_readings,
    pending_terminal_settlements,
    period_episodes,
    scheduled_resource_stops,
    service_use_before,
    stream_collecting,
    streams_collection_before,
    terminal_today,
)
from adapters.sqlite_households.installations import (
    episode_owners,
    insert_owner,
    installation_resource,
    installation_status,
    read_metadata,
)
from adapters.sqlite_households.plans import read_plan, requirement_plan
from adapters.sqlite_households.records import (
    read_histories,
    read_service,
    require_household_status,
    require_revision,
)
from adapters.sqlite_households.reporting_month import require_reporting_month
from adapters.sqlite_households.resolution import (
    applicable_measurement_bindings,
    binding_semantics,
    enforce_distinct_group_contributions,
    enforce_group_contribution_intervals,
    measurement_bindings,
    resolve_subscription,
)
from adapters.sqlite_households.saved_state import (
    assert_reactivation_preserves_saved_periods,
    has_saved_charges,
)
from adapters.sqlite_households.stream_ownership import assert_household_stream
from adapters.sqlite_metering import SQLiteMetering, assert_dated_observation_order
from application.household_storage import (
    HouseholdMeterConfiguration,
    HouseholdMeterCreation,
    HouseholdMeterCreationPreparation,
    HouseholdMeterPreparation,
    HouseholdResumePreparation,
    MeterBindingChoice,
    MeterBindingComponent,
    MeterBindingForm,
    MeterBindingGroup,
    MeterBindingInstallationChoice,
    MeterInstallation,
    MeterMetadata,
    MeterReading,
    NamedHouseholdMeterCreation,
    NamedHouseholdMeterCreationPreparation,
)
from core.catalog import ChargeKind
from core.households import (
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdPlan,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    MeterGroup,
    PhysicalMeter,
    existing_meter_groups,
    has_distinct_meter_choices,
    match_meter_group,
    meter_register_purposes,
    physical_meter,
    preset_structure_signature,
    resolve_effective,
    validate_month,
)
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import StreamSnapshot
from core.service_catalogue import ServiceType
from core.service_presets import BUILT_IN_PRESETS


def preset_binding_groups(
    service: HouseholdService, plan: HouseholdPlan, *, verify_structure: bool = False,
) -> tuple[MeterGroup, ...]:
    preset = next((item for item in BUILT_IN_PRESETS.all()
                   if (item.key, item.version) == (service.preset_key, service.preset_version)), None)
    if preset is None or not preset.channels:
        return ()
    if verify_structure:
        units = {channel.key: channel.unit for channel in preset.channels}
        expected = {(c.key, c.channel_key, units[c.channel_key]) for c in preset.components
                    if c.charge_kind == 'metered' and c.channel_key is not None}
        actual = {(c.key, c.channel_key, c.unit) for c in plan.components if c.kind is ChargeKind.METERED}
        if plan.structure_signature != preset_structure_signature(preset) or actual != expected:
            return ()
    purposes = {item.key: item.channel_key for item in preset.components if item.channel_key is not None}
    components = tuple((c.key, c.channel_key or '', purposes[c.key], c.unit) for c in plan.components
                       if c.kind is ChargeKind.METERED and c.key in purposes)
    return (MeterGroup(preset.key, '', components),) if components else ()

_LEGACY_ZONE_NAMES = {'main': 'Основний', 'day': 'День', 'night': 'Ніч'}

class HouseholdMetering:
    def __init__(self, households: SQLiteHouseholds, clock: Callable[[], date] = date.today):
        self.households = households
        self.clock = clock
        self.meters = SQLiteMetering(households.connection_factory, household_monthly_guard=self._guard_monthly_reading)

    def _guard_monthly_reading(
        self, conn: sqlite3.Connection, snapshot: StreamSnapshot, episode_id: str, reading: MonthlyReading,
    ) -> Callable[[], None]:
        month = reading.month
        clock = self.households._desktop_clock
        require_reporting_month(clock, month)
        household = snapshot.stream.household_id
        stream = snapshot.stream.stream_id
        self.owned(conn, household, stream)
        episode = next((item for item in period_episodes(snapshot, month) if item.episode_id == episode_id), None)
        if episode is None or (episode.closing is not None and episode.closing.month == month):
            raise HouseholdError('Inactive episode endpoint')
        services = tuple(
            resolve_subscription(conn, household, service, month)
            for service in source_consumers(conn, household, stream)
            if service_collecting(conn, household, service, month)
        )
        stops = scheduled_resource_stops(conn, household)
        stopping = {
            service for _, target, _, scope in stops if target == month
            for service, _, _, _ in json.loads(scope)['services']
        }
        services = tuple(service for service in services if service.service.service_id not in stopping and any(
            binding.stream_id == stream for binding in service.bindings
        ))
        if not services:
            raise HouseholdError('Inactive stream endpoint')
        active = {service.service.service_id for service in services}
        if any(
            pending.month < month and pending.service.service.service_id in active
            and any(episode_id in source.episode_ids for source in pending.sources)
            for pending in pending_terminal_settlements(conn, household, stream, terminal_today(clock))
        ):
            raise HouseholdError('Complete prior final readings before continuing collection')
        if any(
            service in active and stream in {source for source, _ in sources}
            for _, target, _, scope in stops if target < month
            for service, sources in json.loads(scope)['sources']
        ):
            raise HouseholdError('Complete the scheduled resource stop before continuing collection')
        assert_monthly_endpoint_mutable(conn, snapshot, episode_id, month, reading.values)
        existing = next((item.values for item in episode.readings if item.month == month), ())
        changed = {value.channel_id for value in existing if value not in reading.values}
        for service in services:
            if any(binding.stream_id == stream and binding.channel_id in changed for binding in service.bindings):
                assert_reading_financially_mutable(conn, household, month, service)
        return lambda: require_reporting_month(clock, month)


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
                    pending_final=next(iter(pending_final_readings(
                        self.households._desktop_clock, conn, snapshot, include_closed=True,
                    )), None),
                )
                for snapshot in self._streams(conn, household_id)
            )

    def _installations(self, conn: sqlite3.Connection, snapshot: StreamSnapshot) -> tuple[MeterInstallation, ...]:
        stream = snapshot.stream
        owners = episode_owners(conn, snapshot)
        base = self._meter(conn, snapshot)
        configuration = self.configuration(conn, stream.household_id, stream.stream_id)
        result = []
        for owner in dict.fromkeys(owners.values()):
            episodes = tuple(e for e in snapshot.episodes if owners[e.episode_id] == owner)
            row = conn.execute('SELECT * FROM household_meter_installations WHERE episode_id=?', (owner,)).fetchone()
            if row is not None and row['household_id'] != stream.household_id:
                continue
            metadata = (read_metadata(row) if row else
                        MeterMetadata(base.name, '', tuple(_LEGACY_ZONE_NAMES.get(c.role, c.role) for c in stream.channels), None))
            latest = episodes[-1]
            installed = installation_status(conn, snapshot, episodes, row)
            history = []
            supplemental = None
            if row and row['physical_final']:
                month, kind, values = json.loads(row['physical_final'])
                supplemental = MeterReading(month, 'final' if kind == 'replacement-final' else kind, tuple(ChannelValue(key, Decimal(value)) for key, value in values))
            for e in episodes:
                history.append(MeterReading(e.opening.month, 'opening', e.opening_values))
                history.extend(MeterReading(r.month, 'monthly', r.values) for r in e.readings)
                if e == latest and supplemental and supplemental.kind == 'monthly':
                    history.append(supplemental)
                if e.closing is not None:
                    history.append(MeterReading(e.closing.month, 'final', e.closing_values or ()))
            if supplemental and supplemental.kind == 'final':
                history.append(supplemental)
            history.reverse()
            history.sort(key=lambda entry: entry.month, reverse=True)
            episode_ids = tuple(e.episode_id for e in episodes)
            result.append(MeterInstallation(
                owner, snapshot, metadata, episode_ids, tuple(history), installed,
                tuple(pending for episode_id in reversed(episode_ids) for pending in pending_final_readings(
                    self.households._desktop_clock, conn, snapshot, include_closed=True, episode_id=episode_id,
                )),
                configuration, row['revision'] if row else 0,
                installation_resource(conn, stream.stream_id, row),
            ))
        return tuple(result)

    def meter_installations(self, household_id: str) -> tuple[MeterInstallation, ...]:
        with self.households.transaction() as conn:
            return tuple(i for snapshot in self._streams(conn, household_id)
                         for i in self._installations(conn, snapshot))

    def record_installations(self, conn: sqlite3.Connection, snapshot: StreamSnapshot) -> None:
        if not snapshot.episodes:
            return
        stream = snapshot.stream
        fallback = MeterMetadata(self._meter(conn, snapshot).name, '', tuple(_LEGACY_ZONE_NAMES.get(c.role, c.role) for c in stream.channels), None)
        for episode_id, owner in episode_owners(conn, snapshot).items():
            insert_owner(conn, episode_id, owner, stream.household_id, fallback)

    @staticmethod
    def _require_reusable_source(conn: sqlite3.Connection, stream_id: str) -> None:
        if conn.execute(
            'SELECT 1 FROM household_meter_installations JOIN metering_episodes USING(episode_id) '
            'WHERE stream_id=? AND removed_month IS NOT NULL LIMIT 1', (stream_id,),
        ).fetchone():
            raise HouseholdError('Лічильник знято. Додайте новий лічильник і прив’яжіть його до послуги.')

    def _resume_installation(self, conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str,
                             values: tuple[ChannelValue, ...]) -> StreamSnapshot:
        self._require_reusable_source(conn, snapshot.stream.stream_id)
        self.record_installations(conn, snapshot)
        current = next((i for i in self._installations(conn, snapshot) if i.installed), None)
        episode_id = uuid4().hex
        result = self.meters._install(conn, snapshot.stream.stream_id, episode_id, month, values, snapshot.revision)
        if current is not None:
            insert_owner(conn, episode_id, current.installation_id, snapshot.stream.household_id, current.metadata)
        return result

    @staticmethod
    def _validate_display(metadata: MeterMetadata, count: int) -> None:
        if (not metadata.name.strip() or len(metadata.zone_names) != count
                or (count > 1 and any(not name.strip() for name in metadata.zone_names))):
            raise HouseholdError('Вкажіть назву лічильника й назви зон.')

    @staticmethod
    def _lifecycle_values(stream: MeasurementStream, values: tuple[Decimal, ...]) -> tuple[ChannelValue, ...]:
        if len(values) != len(stream.channels) or any(not v.is_finite() or v < 0 for v in values):
            raise HouseholdError('Вкажіть невід’ємні показники для всіх зон.')
        return tuple(ChannelValue(c.channel_id, v) for c, v in zip(stream.channels, values, strict=True))

    @staticmethod
    def _lifecycle_month(conn: sqlite3.Connection, household_id: str, month: str) -> None:
        from db_household_migration import assert_cutover
        validate_month(month)
        assert_cutover(conn, household_id, month)

    def add_meter_installation(self, household_id: str, month: str, resource_type: str, metadata: MeterMetadata,
                               openings: tuple[Decimal, ...], units: tuple[str, ...] = ()) -> MeterInstallation:
        if resource_type not in ('electricity', 'gas', 'water', 'custom') or not openings or metadata.removed_on:
            raise HouseholdError('Вкажіть ресурс і початкові показники.')
        self._validate_display(metadata, len(openings))
        if resource_type == 'custom':
            if len(units) != len(openings) or any(not unit.strip() for unit in units):
                raise HouseholdError('Вкажіть одиницю вимірювання для кожної зони.')
            channel_units = tuple(unit.strip() for unit in units)
        else:
            unit = BUILT_IN_PRESETS.get(resource_type).channels[0].unit
            channel_units = (unit,) * len(openings)
        keys = meter_register_purposes(resource_type, len(openings))
        channels = tuple(MeasurementChannel(key, key, unit) for key, unit in zip(keys, channel_units, strict=True))
        stream = MeasurementStream(uuid4().hex, household_id, channels)
        values = self._lifecycle_values(stream, openings)
        with self.households.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            self._lifecycle_month(conn, household_id, month)
            self.meters._create_stream(conn, stream, sync_legacy=False)
            episode = uuid4().hex
            snapshot = self.meters._install(conn, stream.stream_id, episode, month, values, 0)
            insert_owner(conn, episode, episode, household_id, metadata, resource_type)
            return self._installations(conn, snapshot)[0]

    def _retained_installation(self, conn: sqlite3.Connection, household_id: str,
                               expected: MeterInstallation) -> MeterInstallation:
        require_household_status(conn, household_id, archived=False)
        snapshot = self.owned(conn, household_id, expected.snapshot.stream.stream_id)
        current = next((i for i in self._installations(conn, snapshot)
                        if i.installation_id == expected.installation_id), None)
        if current != expected:
            raise HouseholdConflictError('Лічильник змінився. Відкрийте форму знову.')
        return expected

    def edit_meter_installation(self, household_id: str, expected: MeterInstallation,
                                metadata: MeterMetadata) -> MeterInstallation:
        self._validate_display(metadata, len(expected.snapshot.stream.channels))
        if expected.installed and metadata.removed_on:
            raise HouseholdError('Дата зняття доступна для знятого лічильника.')
        with self.households.transaction(write=True) as conn:
            current = self._retained_installation(conn, household_id, expected)
            self.record_installations(conn, current.snapshot)
            conn.execute(
                'UPDATE household_meter_installations SET name=?,serial_number=?,zone_names=?,'
                'installed_on=?,removed_on=?,revision=revision+1 WHERE episode_id=?',
                (metadata.name, metadata.serial_number, json.dumps(metadata.zone_names),
                 metadata.installed_on.isoformat() if metadata.installed_on else None,
                 metadata.removed_on.isoformat() if metadata.removed_on else None, current.installation_id),
            )
            return next(i for i in self._installations(conn, current.snapshot)
                        if i.installation_id == current.installation_id)

    def remove_meter_installation(self, household_id: str, expected: MeterInstallation, month: str,
                                  finals: tuple[Decimal, ...], removed_on: date | None) -> MeterInstallation:
        with self.households.transaction(write=True) as conn:
            current = self._retained_installation(conn, household_id, expected)
            if not current.installed:
                raise HouseholdError('Лічильник уже знято.')
            self._lifecycle_month(conn, household_id, month)
            snapshot = current.snapshot
            stream = snapshot.stream
            values = self._lifecycle_values(stream, finals)
            episode = snapshot.episodes[-1]
            self.meters._boundary(snapshot, month)
            assert_stream_mutable(conn, household_id, stream.stream_id, month, physical_date=removed_on)
            terminal = terminal_month_before_write(conn, snapshot, month, episode.episode_id)
            if terminal is not None:
                raise HouseholdError(f'Спочатку подайте кінцеві показники за {terminal}.')
            for value in values:
                latest = next(v.value for reading in current.history for v in reading.values
                              if v.channel_id == value.channel_id)
                if value.value < latest:
                    raise HouseholdError('Кінцевий показник менший за останній збережений.')
            consumers = [
                (service, binding.component_key, source.stream_id, source.channel_id, source.unit)
                for service in source_consumers(conn, household_id, stream.stream_id)
                if service_collecting(conn, household_id, service, month, observed_on=removed_on)
                if conn.execute('SELECT 1 FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month<=?',
                                (household_id, service, month)).fetchone()
                for binding in measurement_bindings(conn, household_id, service, month)
                for source in binding.sources if source.stream_id == stream.stream_id
            ]
            displaced = {
                (service, component, source, channel, unit)
                for service, component, raw in conn.execute(
                    'SELECT service_id,component_key,displaced_sources FROM household_manual_meter_bindings '
                    'WHERE household_id=? AND effective_month=?', (household_id, month),
                )
                for source, channel, unit in json.loads(raw).get('sources', ())
                if source == stream.stream_id and service_collecting(conn, household_id, service, month)
            }
            previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7] if month != '0001-01' else None
            replacement_final = bool(displaced) and episode.closing is not None and episode.closing.month == previous
            if episode.closing is None or replacement_final:
                consumers = sorted(set(consumers) | displaced)
            for service in {consumer[0] for consumer in consumers}:
                enforce_distinct_group_contributions(conn, household_id, service, month, tuple(
                    (component, source) for owner, component, source, _, _ in consumers if owner == service
                ))
            if consumers and conn.execute(
                'SELECT 1 FROM household_periods p WHERE household_id=? AND month=? '
                'AND NOT EXISTS (SELECT 1 FROM household_partial_periods q WHERE q.household_id=p.household_id AND q.month=p.month)',
                (household_id, month),
            ).fetchone():
                raise HouseholdError('Період за цей місяць уже збережено.')
            self.record_installations(conn, snapshot)
            supplemental = None
            if episode.closing is None:
                monthly = next((r for r in episode.readings if r.month == month), None)
                if monthly is not None:
                    supplemental = (month, 'monthly', monthly.values)
                snapshot = self.meters._remove(
                    conn, stream.stream_id, episode.episode_id, month, values, snapshot.revision,
                    observed_on=removed_on.isoformat() if removed_on else None,
                )
            else:
                assert_dated_observation_order(
                    conn, household_id, stream.stream_id, episode.episode_id,
                    removed_on.isoformat() if removed_on else month + '-32', values,
                )
                supplemental = (month, 'replacement-final' if replacement_final else 'final', values)
            if supplemental is not None:
                endpoint_month, kind, endpoints = supplemental
                supplemental = json.dumps((endpoint_month, kind, [(v.channel_id, str(v.value)) for v in endpoints]))
            conn.execute('UPDATE household_meter_installations SET removed_on=?,removed_month=?,'
                         'physical_final=?,final_consumers=?,revision=revision+1 WHERE episode_id=?',
                         (removed_on.isoformat() if removed_on else None, month, supplemental, json.dumps(consumers), current.installation_id))
            conn.execute('UPDATE household_stream_collection SET dormant_after_month=NULL,revision=revision+1 '
                         'WHERE stream_id=? AND dormant_after_month IS NOT NULL', (stream.stream_id,))
            return next(i for i in self._installations(conn, snapshot)
                        if i.installation_id == current.installation_id)

    def _binding_requirements(
        self, conn: sqlite3.Connection, service: HouseholdService, plan: HouseholdPlan, month: str,
        snapshots: tuple[StreamSnapshot, ...],
    ) -> tuple[tuple[MeterGroup, ...], tuple[tuple[PhysicalMeter, str], ...]]:
        household = service.household_id
        stock = []
        evidence = []
        for snapshot in snapshots:
            stream = snapshot.stream
            # Empty legacy electricity streams can identify dated register bindings.
            # Selectable stock still comes only from actual installations below.
            if not snapshot.episodes and {
                (channel.channel_id, channel.role, channel.unit) for channel in stream.channels
            } == {('night', 'night', 'кВт·год'), ('day', 'day', 'кВт·год')} and len(stream.channels) == 2:
                evidence.append(PhysicalMeter(stream.stream_id, 'electricity', tuple(
                    (channel.role, MeterCapability(stream.stream_id, channel.channel_id, channel.unit))
                    for channel in stream.channels
                )))
            for installation in self._installations(conn, snapshot):
                opening = next(e.opening.month for e in snapshot.episodes
                               if e.episode_id == installation.episode_ids[0])
                meter = physical_meter(installation.installation_id, installation.resource_type,
                                       True, opening, snapshot, household, month)
                if meter is not None:
                    evidence.append(meter)
                    if installation.installed:
                        stock.append((meter, installation.metadata.name))
        if service.catalog_service_id is None:
            groups = preset_binding_groups(service, plan)
        else:
            bindings = applicable_measurement_bindings(conn, household, service.service_id, month)
            try:
                groups = existing_meter_groups(plan.components, service.catalog_service_id, bindings, tuple(evidence))
            except HouseholdError:
                groups = ()
        return groups, tuple(stock)

    def service_meter_requirements_met(self, household: str, service_id: str, month: str) -> bool:
        with self.households.transaction() as conn:
            service = resolve_subscription(conn, household, service_id, month)
            if service.plan is None:
                return False
            plan = requirement_plan(conn, service.plan.plan_id)
            groups, stock = self._binding_requirements(
                conn, service.service, plan, month, self._streams(conn, household),
            )
            preset_groups = preset_binding_groups(service.service, plan, verify_structure=True)
            if preset_groups:
                bindings = service.measurement_bindings
                if bindings is None:
                    bindings = measurement_bindings(conn, household, service_id, month)
                bound_sources = {(binding.component_key, binding.role_key): binding.sources
                                 for binding in bindings}
                groups = preset_groups
            else:
                bound_sources = {}

            def matches(group: MeterGroup, meter: PhysicalMeter) -> bool:
                if meter.resource is not None or not bound_sources:
                    return match_meter_group(group, meter) is not None
                sources = match_meter_group(group, replace(meter, resource=group.resource))
                return sources is not None and all(
                    source in bound_sources.get((component, role), ())
                    for (component, role, _, _), source in zip(group.components, sources, strict=True)
                )

            return bool(groups) and has_distinct_meter_choices(tuple(
                tuple((meter.identity,) for meter, _ in stock if matches(group, meter))
                for group in groups
            ))

    def _binding_form(self, conn: sqlite3.Connection, context: HouseholdContext,
                      service_id: str, month: str) -> MeterBindingForm:
        household = context.household_id
        if context.workspace_kind != 'household' or household is None:
            raise HouseholdError('Оберіть оселю.')
        require_household_status(conn, household, archived=False)
        self._lifecycle_month(conn, household, month)
        require_assignment_open(conn, household, service_id, month)
        service = resolve_subscription(conn, household, service_id, month)
        if service.plan is None:
            raise HouseholdError('Для цієї послуги немає тарифу з показниками.')
        plan = requirement_plan(conn, service.plan.plan_id)
        components = tuple(
            MeterBindingComponent(c.key, c.channel_key or '', c.title, c.unit)
            for c in plan.components if c.kind is ChargeKind.METERED
        )
        if not components:
            raise HouseholdError('Ця послуга не використовує лічильники.')
        snapshots = self._streams(conn, household)
        requirements, stock = self._binding_requirements(conn, service.service, plan, month, snapshots)
        choices = {}
        options: dict[str, list[MeterBindingInstallationChoice]] = {
            group.identity: [] for group in requirements
        }
        for meter, caption in stock:
            for group in requirements:
                sources = match_meter_group(group, meter)
                if sources is None:
                    continue
                options[group.identity].append(MeterBindingInstallationChoice(meter.identity, caption, sources))
                for source in sources:
                    role = next(role for role, capability in meter.channels if capability == source)
                    choices[source] = MeterBindingChoice(
                        source.stream_id, source.channel_id, caption, source.unit, role)
        groups = tuple(MeterBindingGroup(tuple(component[0] for component in group.components),
                                        tuple(options[group.identity])) for group in requirements)
        state: list[tuple[object, ...]] = [('service', service)]
        for table in ('household_assignments', 'household_activity', 'household_periods',
                      'household_manual_meter_bindings', 'household_meter_installations',
                      'utility_measurement_bindings', 'household_component_bindings'):
            state.extend((table, *tuple(row)) for row in conn.execute(
                f'SELECT * FROM {table} WHERE household_id=? ORDER BY rowid', (household,)
            ))
        state.append(('streams', snapshots))
        state.append(('cutoffs', subscription_cutoffs(conn, household, service_id)))
        return MeterBindingForm(context, service_id, month, measurement_bindings(conn, household, service_id, month),
                                tuple(choices.values()), components, tuple(state), groups)

    def meter_binding_form(self, context: HouseholdContext, service_id: str, month: str) -> MeterBindingForm:
        with self.households.transaction() as conn:
            return self._binding_form(conn, context, service_id, month)

    def submit_meter_bindings(self, form: MeterBindingForm,
                              bindings: tuple[MeasurementBinding, ...]) -> HouseholdService:
        household = form.context.household_id
        if household is None:
            raise HouseholdError('Оберіть оселю.')
        service_id, month = form.service_id, form.month
        with self.households.transaction(write=True) as conn:
            if self._binding_form(conn, form.context, service_id, month) != form:
                raise HouseholdConflictError('Налаштування змінилися. Відкрийте форму знову.')
            components = {c.component_key: c for c in form.components}
            current = {b.component_key: b for b in form.bindings}
            if len({b.component_key for b in bindings}) != len(bindings):
                raise HouseholdError('Вкажіть прив’язку кожного компонента один раз.')
            changes = {}
            for binding in bindings:
                component = components.get(binding.component_key)
                if (component is None or binding.agreement_id != service_id or binding.effective_month != month
                        or binding.role_key != component.role_key):
                    raise HouseholdError('Оберіть сумісний лічильник для компонента послуги.')
                old = current.get(binding.component_key)
                if old is None or (frozenset(old.sources), old.operation) != (
                    frozenset(binding.sources), binding.operation,
                ):
                    changes[binding.component_key] = binding
            remaining = set(changes)
            for group in form.groups:
                if not remaining.intersection(group.component_keys):
                    continue
                supplied = tuple(changes.get(key, current.get(key)) for key in group.component_keys)
                by_stream = {choice.sources[0].stream_id: choice.sources for choice in group.choices}
                streams = {source.stream_id for source in supplied[0].sources} if supplied[0] else set()
                if not streams or not streams <= by_stream.keys():
                    raise HouseholdError('Оберіть сумісний встановлений лічильник для кожної групи.')
                for index, binding in enumerate(supplied):
                    expected = {by_stream[stream][index] for stream in streams}
                    if binding is None or set(binding.sources) != expected:
                        raise HouseholdError('Оберіть ті самі лічильники для всіх регістрів групи.')
                remaining.difference_update(group.component_keys)
            if remaining:
                raise HouseholdError('Оберіть сумісний лічильник для компонента послуги.')
            if not changes:
                return read_service(conn, household, service_id)
            bindings = tuple(changes.values())
            saved = {row[0]: binding_semantics(measurement_bindings(conn, household, service_id, row[0]))
                     for row in conn.execute(
                         'SELECT month FROM household_periods p WHERE household_id=? AND month>=? AND ('
                         'NOT EXISTS (SELECT 1 FROM household_partial_periods q WHERE q.household_id=p.household_id AND q.month=p.month) '
                         'OR EXISTS (SELECT 1 FROM household_charges c WHERE c.household_id=p.household_id AND c.month=p.month AND c.service_id=?))',
                         (household, month, service_id),
                     )}
            uses = service_use_before(conn, household, service_id, month, bindings)
            collection = streams_collection_before(conn, household, uses, month)
            old_sources = {b.component_key: b.sources for b in form.bindings}
            evidence = {
                binding.component_key: displaced_replacement_sources(
                    conn, household, service_id, month, old_sources.get(binding.component_key, ()), binding,
                ) for binding in bindings
            }
            for binding in bindings:
                displaced = evidence[binding.component_key]
                conn.execute(
                    'INSERT INTO household_manual_meter_bindings '
                    '(household_id,service_id,effective_month,component_key,sources,displaced_sources) VALUES (?,?,?,?,?,?) '
                    'ON CONFLICT(household_id,service_id,effective_month,component_key) DO UPDATE SET '
                    'sources=excluded.sources,displaced_sources=excluded.displaced_sources',
                    (household, service_id, month, binding.component_key, json.dumps(
                        [(source.stream_id, source.channel_id, source.unit) for source in binding.sources]
                    ), json.dumps(displaced)),
                )
            enforce_group_contribution_intervals(conn, household, service_id, month)
            if any(binding_semantics(measurement_bindings(conn, household, service_id, saved_month)) != semantics
                   for saved_month, semantics in saved.items()):
                raise HouseholdError('Зміна прив’язки впливає на збережений період.')
            earliest = (self.clock().replace(day=1) - timedelta(days=1)).isoformat()[:7]
            check_gained_streams(conn, household, service_id, uses, earliest)
            finish_collection_change(conn, household, collection, earliest)
            conn.execute('UPDATE household_services SET revision=revision+1 WHERE household_id=? AND service_id=?',
                         (household, service_id))
            return read_service(conn, household, service_id)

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
            for table in ('household_activity', 'household_assignments', 'household_component_bindings', 'utility_agreements', 'utility_measurement_bindings', 'utility_activity_metadata', 'utility_assignment_metadata', 'household_manual_meter_bindings'):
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
        if action == 'install':
            self._require_reusable_source(conn, stream_id)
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
                return self._resume_installation(conn, snapshot, expected.operation_month, values)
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
                self._resume_installation(conn, snapshot, month, supplied[stream_id])
            if set(supplied) != required:
                raise HouseholdError('Unexpected resumption opening')
            revision = service.revision + 1
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=1,revision=excluded.revision', (household_id, service_id, month, 1, revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            for stream_id in required:
                conn.execute('UPDATE household_stream_collection SET last_active_month=?,dormant_after_month=NULL,revision=revision+1 WHERE stream_id=?', (month, stream_id))
            configuration.sync_service(conn, household_id, service_id, mutation='activity', effective_month=month)
            return read_service(conn, household_id, service_id)
