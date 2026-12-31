"""Atomic household month snapshots with explicit episode-local quantities."""
import json
import sqlite3
from calendar import monthrange
from dataclasses import asdict, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from adapters.household_ledger import assert_reading_account_mutable
from adapters.household_metering import HouseholdMetering
from adapters.household_migration_history import imported_reading_sources
from adapters.provider_availability import (
    ended_canonical_stream,
    terminal_month_before_write,
)
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.accounts import require_selected_household
from adapters.sqlite_households.availability import service_collecting
from adapters.sqlite_households.collection import (
    TerminalSettlement,
    assert_monthly_endpoint_mutable,
    close_dormant_stream,
    finish_collection_change,
    first_installation_binding,
    pending_terminal_settlements,
    period_episodes,
    period_services,
    prepare_resource_stop,
    prepare_terminal_settlement,
    replacement_snapshot,
    requires_legacy_installation,
    requires_resumption_opening,
    resource_stop_scope,
    scheduled_resource_stops,
    streams_collection_before,
    subscription_streams,
    terminal_boundary,
    terminal_today,
)
from adapters.sqlite_households.installations import episode_owners
from adapters.sqlite_households.records import (
    read_histories,
    read_service,
    require_household_status,
)
from adapters.sqlite_households.resolution import (
    read_quantity_defaults,
    resolve_subscription,
)
from adapters.sqlite_households.saved_state import charge_write_scope, has_saved_charges
from adapters.sqlite_households.subscription_configuration import (
    prepare_subscription,
    write_provider_handoff,
)
from adapters.sqlite_households.subscriptions import write_activity_boundary
from adapters.sqlite_metering import SQLiteMetering, assert_dated_observation_order
from application.household_storage import (
    HouseholdChargeSnapshot,
    HouseholdPeriodEditor,
    HouseholdPeriodSnapshot,
    HouseholdSavedReading,
    HouseholdServiceQuantities,
    HouseholdStreamInput,
    HouseholdTerminalPreparation,
    ServiceChange,
    ServiceConfigurationPreparation,
)
from core.billing import MONEY_QUANTUM
from core.catalog import ChargeKind, MeterChannelDefinition, UtilityDefinition
from core.households import (
    HouseholdComponentBinding,
    HouseholdConflictError,
    HouseholdError,
    HouseholdService,
    MeterCapability,
    ResolvedService,
    aggregate_measurement,
    next_month,
    validate_month,
)
from core.metering import (
    ChannelValue,
    MeterBoundary,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import MeteringStorageError
from core.period_workflow import (
    BilledUpdate,
    ChargeLineSnapshot,
    NamedValue,
    UnavailablePricingError,
    UtilityPeriodInput,
    calculate_utility_period,
    split_component_amounts,
    validate_monthly_amount,
)
from core.reminders import Reminder, ReminderKind
from core.service_catalogue import TariffMeasurementRole, parse_zone_role
from core.service_presets import BUILT_IN_PRESETS
from core.services import BillingMode


def _tariff_reading_roles(conn, plan_id):
    roles = (TariffMeasurementRole(*row) for row in conn.execute(
        'SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=?', (plan_id,),
    ))
    return tuple(sorted(roles, key=lambda role: parse_zone_role(role.role_key)))


def _saved_charge_order(charges):
    if charges and all(json.loads(charge.provenance).get('source_kind') == 'legacy_import' for charge in charges):
        return tuple(sorted(charges, key=lambda charge: json.loads(charge.provenance)['raw_source'].get('source_order', 0)))
    return charges


class HouseholdPeriods:
    def __init__(self, households: SQLiteHouseholds):
        self.households = households
        self.metering = HouseholdMetering(households)

    def prepare_provider_handoff(self, command: ServiceChange) -> ServiceConfigurationPreparation:
        with self.households.transaction() as conn:
            return self._prepare_provider_handoff(conn, command)

    def _prepare_provider_handoff(self, conn, command: ServiceChange) -> ServiceConfigurationPreparation:
        day = command.dated_handoff
        if day is None:
            raise HouseholdError('Оберіть дату зміни постачальника')
        if command.installation_context is not None:
            require_selected_household(conn, command.installation_context)
        expected = prepare_subscription(conn, command)
        terminal = prepare_terminal_settlement(
            conn, command.household_id, command.service_id, command.effective_month,
            terminal_today(self.households._desktop_clock), closure_date=day, provider_switch=True,
        )
        if terminal is None or terminal.saved_charge is not None or terminal.covering_month is not None:
            raise HouseholdError('Для цієї дати немає обліку, який можна передати')
        endpoints = tuple((source.snapshot.stream.stream_id, endpoint)
                          for source in terminal.sources for endpoint in source.missing_endpoints)
        service = terminal.service
        prior_handoff = conn.execute(
            'SELECT 1 FROM household_provider_handoffs h WHERE h.household_id=? AND h.successor_service_id=? '
            'AND NOT EXISTS (SELECT 1 FROM household_terminal_settlements t WHERE t.household_id=h.household_id '
            'AND t.month=h.month AND t.service_id=h.retiring_service_id)',
            (command.household_id, command.service_id),
        ).fetchone()
        handoff = HouseholdTerminalPreparation(
            command.household_id, command.service_id, command.effective_month, day, False,
            ((service.service, service.assignment.account_id, ()),), endpoints, terminal.actionable and prior_handoff is None, (terminal,),
        )
        return replace(expected, handoff=handoff)

    def commit_provider_handoff(
        self, expected: ServiceConfigurationPreparation, readings: tuple[HouseholdStreamInput, ...],
    ) -> HouseholdService:
        command = expected.command
        if not isinstance(command, ServiceChange) or command.dated_handoff is None:
            raise HouseholdError('Оберіть дату зміни постачальника')
        with self.households.transaction(write=True) as conn:
            actual = self._prepare_provider_handoff(conn, command)
            if actual != expected:
                raise HouseholdConflictError('Стан обліку змінився. Відкрийте форму знову')
            day = command.dated_handoff
            today = terminal_today(self.households._desktop_clock)
            if day > today and readings:
                raise HouseholdError('Збережіть кінцеві показники в день зміни або пізніше')
            if day <= today and (actual.handoff is None or not actual.handoff.actionable):
                raise HouseholdError('Кінцеві показники недоступні для цієї дати')
            successor = write_provider_handoff(conn, expected)
            if day <= today:
                terminal = prepare_terminal_settlement(conn, command.household_id, command.service_id,
                                                       command.effective_month, today, closure_date=day)
                if terminal is None:
                    raise HouseholdConflictError('Стан обліку змінився')
                self.save_terminal(conn, terminal, readings)
            return successor

    def prepare_terminal(
        self, household_id: str, service_id: str, closure_date: date, *, resource_stop: bool,
    ) -> HouseholdTerminalPreparation:
        with self.households.transaction() as conn:
            return self._prepare_terminal(conn, household_id, service_id, closure_date, resource_stop)

    def _prepare_terminal(self, conn, household, service, day, resource_stop):
        require_household_status(conn, household, archived=False)
        today = terminal_today(self.households._desktop_clock)
        month = day.isoformat()[:7]
        after = next_month(month)
        if resource_stop:
            impact = prepare_resource_stop(conn, household, service, month, today, closure_date=day)
            identities, settlements = impact.service_ids, impact.settlements
        elif terminal_boundary(conn, household, service, month):
            terminal = prepare_terminal_settlement(conn, household, service, month, today, closure_date=day)
            identities, settlements = ((service,), (terminal,)) if terminal else ((), ())
        else:
            identities, settlements = (), ()
        if not identities:
            raise HouseholdError('Для цієї дати немає обліку, який можна завершити')
        services = []
        histories = []
        for identity in identities:
            assignments, activities = read_histories(conn, household, identity)
            account = next(assignment.account_id for assignment in reversed(assignments) if assignment.effective_month <= month)
            resumptions = tuple(a.effective_month for a in activities if a.active and a.effective_month > after)
            services.append((read_service(conn, household, identity), account, resumptions))
            histories.append((assignments, activities))
            if resource_stop and has_saved_charges(conn, household, identity, after, next(iter(resumptions), None)):
                raise HouseholdError('Припинення обліку зачіпає збережене нарахування')
        for root, target, _, retained in scheduled_resource_stops(conn, household):
            scheduled_services = {item[0] for item in json.loads(retained)['services']}
            if target == month and scheduled_services.intersection(identities) and (
                not resource_stop or root != service
            ):
                raise HouseholdConflictError('Для цих послуг уже заплановано припинення обліку')
        for terminal in settlements:
            terminal_service = terminal.service.service
            if terminal_service.starts_on is not None and day < terminal_service.starts_on:
                raise HouseholdError('Дата завершення передує зміні постачальника')
            predecessor = conn.execute(
                'SELECT retiring_service_id FROM household_provider_handoffs '
                'WHERE household_id=? AND successor_service_id=? AND month<=?',
                (household, terminal_service.service_id, month),
            ).fetchone()
            related = {terminal_service.service_id} if predecessor is None else {terminal_service.service_id, predecessor[0]}
            for source in terminal.sources:
                stream = source.snapshot.stream.stream_id
                if any(
                    older.service.service.service_id in related
                    and (older.month < month or (predecessor is not None and older.service.service.service_id == predecessor[0]))
                    and any(previous.snapshot.stream.stream_id == stream
                            and set(previous.episode_ids).intersection(source.episode_ids)
                            and set(previous.channels).intersection(source.channels)
                            for previous in older.sources)
                    for older in pending_terminal_settlements(conn, household, stream, today)
                ):
                    raise HouseholdError('Спочатку збережіть попередні кінцеві показники цієї послуги')
        if any(terminal.covering_month is not None for terminal in settlements):
            raise HouseholdError('Споживання вже враховано в наступному нарахуванні')
        if any(conn.execute(
            'SELECT 1 FROM household_terminal_settlements WHERE household_id=? AND month=? AND service_id=?',
            (household, month, terminal.service.service.service_id),
        ).fetchone() for terminal in settlements):
            raise HouseholdError('Ці кінцеві показники вже збережено')
        endpoints = tuple(dict.fromkeys(
            (source.snapshot.stream.stream_id, endpoint)
            for terminal in settlements if terminal.saved_charge is None
            for source in terminal.sources for endpoint in source.missing_endpoints
        ))
        scheduled = conn.execute(
            'SELECT closure_date,scope FROM household_resource_stops WHERE household_id=? AND service_id=? AND month=?',
            (household, service, month),
        ).fetchone() if resource_stop else None
        scope = resource_stop_scope(services, settlements)
        if scheduled is not None and tuple(scheduled) != (day.isoformat(), scope):
            raise HouseholdConflictError('Заплановане припинення обліку змінилося')
        return HouseholdTerminalPreparation(
            household, service, month, day, resource_stop, tuple(services), endpoints,
            day <= today and all(terminal.actionable for terminal in settlements),
            (scope, settlements, tuple(histories), scheduled is not None),
        )

    def commit_terminal(self, expected: HouseholdTerminalPreparation, readings: tuple[HouseholdStreamInput, ...]) -> None:
        with self.households.transaction(write=True) as conn:
            self._commit_terminal(conn, expected, readings)

    def _commit_terminal(self, conn, expected, readings):
        household, identity, day = expected.household_id, expected.service_id, expected.closure_date
        actual = self._prepare_terminal(conn, household, identity, day, expected.resource_stop)
        if actual != expected:
            raise HouseholdConflictError('Стан обліку змінився. Відкрийте форму знову')
        scope, _, _, scheduled = actual.authority
        today = terminal_today(self.households._desktop_clock)
        if day > today and actual.resource_stop and not scheduled and not readings:
            conn.execute('INSERT INTO household_resource_stops VALUES (?,?,?,?,?)',
                         (household, identity, actual.month, day.isoformat(), scope))
            return
        if not actual.actionable:
            raise HouseholdError('Кінцеві показники недоступні для цієї дати')
        supplied = {}
        for entry in readings:
            if entry.month not in (actual.month, None) or not entry.values:
                raise HouseholdError('Некоректні кінцеві показники')
            for value in entry.values:
                key = entry.stream_id, entry.episode_id, value.channel_id
                if key in supplied:
                    raise HouseholdError('Кінцевий показник продубльовано')
                supplied[key] = value
        required = {(stream, endpoint.episode_id, endpoint.channel_id) for stream, endpoint in actual.endpoints}
        if set(supplied) != required:
            raise HouseholdError('Введіть усі потрібні кінцеві показники')
        if actual.resource_stop:
            after = next_month(actual.month)
            streams = {stream for service, _, _ in actual.services
                       for stream in subscription_streams(conn, household, service.service_id)}
            before = streams_collection_before(conn, household, streams, after)
            for service, _, _ in actual.services:
                write_activity_boundary(conn, service, after, False)
            finish_collection_change(conn, household, before, None, defer_closure=True)
        for service, _, _ in actual.services:
            terminal = prepare_terminal_settlement(conn, household, service.service_id, actual.month, today, closure_date=day)
            if terminal is None:
                continue
            entries = tuple(
                HouseholdStreamInput(stream, endpoint.episode_id, (supplied[stream, endpoint.episode_id, endpoint.channel_id],))
                for source in terminal.sources if terminal.saved_charge is None
                for stream in (source.snapshot.stream.stream_id,)
                for endpoint in source.missing_endpoints
            )
            self.save_terminal(conn, terminal, entries)
        if scheduled:
            conn.execute('DELETE FROM household_resource_stops WHERE household_id=? AND service_id=? AND month=?',
                         (household, identity, actual.month))
        if terminal_today(self.households._desktop_clock) < day:
            raise HouseholdConflictError('Дата завершення обліку змінилася')

    def save_terminal(
        self, conn: sqlite3.Connection, expected: TerminalSettlement,
        readings: tuple[HouseholdStreamInput, ...] = (),
    ) -> HouseholdPeriodSnapshot:
        """Settle one retained agreement within the lifecycle owner's write transaction."""
        if not conn.in_transaction:
            raise HouseholdError('Terminal settlement requires a household write transaction')
        service = expected.service.service
        household, identity, month = service.household_id, service.service_id, expected.month
        clock = self.households._desktop_clock
        require_household_status(conn, household, archived=False)
        actual = prepare_terminal_settlement(
            conn, household, identity, month, terminal_today(clock), closure_date=expected.closure_date,
        )
        if actual != expected:
            raise HouseholdConflictError('Terminal settlement changed')
        if actual is None or actual.closure_date is None or not actual.actionable:
            raise HouseholdError('Terminal settlement is unavailable for this date')
        if conn.execute(
            'SELECT 1 FROM household_terminal_settlements WHERE household_id=? AND month=? AND service_id=?',
            (household, month, identity),
        ).fetchone():
            raise HouseholdConflictError('Terminal interval is already settled')
        supplied: dict[tuple[str, str, str], ChannelValue] = {}
        snapshots = {}
        observations = []
        for endpoint in readings:
            if endpoint.month not in (None, month) or not endpoint.values:
                raise HouseholdError('Invalid terminal endpoint')
            for value in endpoint.values:
                key = (endpoint.stream_id, endpoint.episode_id, value.channel_id)
                if key in supplied:
                    raise HouseholdError('Duplicate terminal endpoint')
                if not isinstance(value.value, Decimal) or not value.value.is_finite() or value.value < 0:
                    raise HouseholdError('Terminal readings must be finite nonnegative decimal values')
                supplied[key] = value
        if actual.saved_charge is not None:
            if supplied:
                raise HouseholdError('A saved interval already has frozen readings')
        else:
            resolved, snapshots, observations = self._terminal_snapshots(conn, actual, supplied, actual.closure_date)
            consumptions = {
                key: calculate_monthly_consumption(
                    snapshot.stream, snapshot.episodes, month, allow_reporting_gaps=True,
                )
                for key, snapshot in snapshots.items()
            }
            from db_household_migration import is_imported_placeholder
            placeholder = is_imported_placeholder(conn, household, month)
            inserted = conn.execute(
                'INSERT OR IGNORE INTO household_periods(household_id,month) VALUES (?,?)',
                (household, month),
            ).rowcount
            if inserted or placeholder:
                conn.execute('INSERT INTO household_partial_periods VALUES (?,?)', (household, month))
            if not inserted and not placeholder:
                conn.execute(
                    'UPDATE household_periods SET revision=revision+1 WHERE household_id=? AND month=?',
                    (household, month),
                )
            with charge_write_scope(conn, 'period_save', ((household, month, identity),)):
                self._save_charge(
                    conn, resolved, month, UtilityPeriodInput(identity), snapshots, consumptions,
                    terminal_date=actual.closure_date, agreement_interval=actual.agreement_interval,
                )
        conn.execute('INSERT INTO household_terminal_settlements VALUES (?,?,?,?,?)', (
            household, month, identity, actual.closure_date.isoformat(),
            json.dumps({
                'assignment_month': actual.service.assignment.effective_month,
                'observations': observations,
                'installations': [source.installation_dates for source in actual.sources],
                'reused_charge': actual.saved_charge is not None,
            }, default=str, sort_keys=True),
        ))
        for source in actual.sources:
            if not source.accounting_close:
                continue
            snapshot = source.snapshot
            stream = snapshot.stream.stream_id
            if any(pending.month == month for pending in pending_terminal_settlements(conn, household, stream, terminal_today(clock))):
                continue
            if actual.saved_charge is not None:
                self.metering.close_dormant(conn, household, stream, month)
                continue
            opened = next(e for e in snapshot.episodes if e.closing is None)
            billed_episode = next(e for e in snapshots[stream].episodes if e.episode_id == opened.episode_id)
            final = next(reading.values for reading in billed_episode.readings if reading.month == month)
            self.metering.record_installations(conn, snapshot)
            close_dormant_stream(
                conn, household, stream, month, final_values=final, observed_on=actual.closure_date.isoformat(),
            )
        if terminal_today(clock) < actual.closure_date:
            raise HouseholdConflictError('Terminal settlement date is no longer eligible')
        return self._read(conn, household, month)

    def _terminal_snapshots(
        self, conn: sqlite3.Connection, actual: TerminalSettlement,
        supplied: dict[tuple[str, str, str], ChannelValue], closure_date: date,
    ):
        month = actual.month
        day = closure_date.isoformat()
        household = actual.service.service.household_id
        resolved, snapshots = self._billing_snapshots(conn, actual.service, month, {
            source.billing_snapshot.stream.stream_id: source.billing_snapshot for source in actual.sources
        })
        observations = []
        for source in actual.sources:
            stream = source.billing_snapshot.stream.stream_id
            snapshot = snapshots[stream]
            dated = {(episode, value.channel_id): (value, kind) for episode, value, kind in source.dated_values}
            episodes = []
            for episode in snapshot.episodes:
                if episode.episode_id not in source.episode_ids or (
                    episode.closing is not None and episode.closing.month == month
                ):
                    episodes.append(episode)
                    continue
                existing = next((r.values for r in episode.readings if r.month == month), ())
                final = {v.channel_id: v for v in existing}
                for channel in source.channels:
                    key = stream, episode.episode_id, channel
                    month_end = actual.agreement_interval is None and closure_date.day == monthrange(closure_date.year, closure_date.month)[1]
                    observed = dated.get((episode.episode_id, channel))
                    if observed is not None:
                        value, kind = observed
                    elif month_end and channel in final:
                        value, kind = final[channel], 'ordinary'
                    else:
                        value, kind = supplied.pop(key, None), 'dated'
                    if value is None:
                        raise HouseholdError('Complete terminal reading values are required')
                    if channel in final and value.value > final[channel].value:
                        raise HouseholdError('Final reading exceeds a later month-end reading')
                    if actual.agreement_interval is not None:
                        original = next(item for item in source.snapshot.episodes if item.episode_id == episode.episode_id)
                        physical_final = next((item.value for item in original.closing_values or ()
                                               if item.channel_id == channel), None)
                        if physical_final is not None and value.value > physical_final:
                            raise HouseholdError('Показник передачі перевищує пізніший показник зняття лічильника')
                    assert_dated_observation_order(conn, household, stream, episode.episode_id, day, (value,))
                    final[channel] = value
                    ordinary = next((v.value for v in existing if v.channel_id == channel), None)
                    observations.append({'stream_id': stream, 'episode_id': episode.episode_id,
                                         'channel_id': channel, 'value': value.value, 'date': day,
                                         'accounting_close': source.accounting_close,
                                         'observation_kind': kind,
                                         'ordinary_value': ordinary})
                episodes.append(replace(
                    episode, readings=tuple(r for r in episode.readings if r.month != month)
                    + (MonthlyReading(month, tuple(final.values())),),
                ))
            snapshots[stream] = replace(snapshot, episodes=tuple(episodes))
        if supplied:
            raise HouseholdError('Unexpected terminal endpoint identity')
        return resolved, snapshots, observations

    @staticmethod
    def _successor_interval(conn, service: ResolvedService, month: str) -> tuple[date, date] | None:
        row = conn.execute(
            'SELECT switch_date FROM household_provider_handoffs WHERE household_id=? AND successor_service_id=? AND month=?',
            (service.service.household_id, service.service.service_id, month),
        ).fetchone()
        if row is None:
            return None
        start = date.fromisoformat(row[0])
        return start, start.replace(day=monthrange(start.year, start.month)[1]) + timedelta(days=1)

    @staticmethod
    def _with_handoff_baseline(conn, service: ResolvedService, snapshot, month: str):
        row = conn.execute(
            'SELECT h.month,h.switch_date,t.payload FROM household_provider_handoffs h '
            'JOIN household_terminal_settlements t ON t.household_id=h.household_id AND t.month=h.month '
            'AND t.service_id=h.retiring_service_id '
            'WHERE h.household_id=? AND h.successor_service_id=? AND h.month<=?',
            (service.service.household_id, service.service.service_id, month),
        ).fetchone()
        if row is None:
            return snapshot
        handoff_month, switch_date, payload = row
        if handoff_month < month and conn.execute(
            'SELECT 1 FROM household_charges WHERE household_id=? AND service_id=? AND month=?',
            (service.service.household_id, service.service.service_id, handoff_month),
        ).fetchone():
            return snapshot
        settlement = json.loads(payload)
        observations = {}
        for item in settlement['observations']:
            if item['stream_id'] != snapshot.stream.stream_id:
                continue
            observations.setdefault(item['episode_id'], {})[item['channel_id']] = ChannelValue(
                item['channel_id'], Decimal(item['value']),
            )
        if month == handoff_month:
            # The replacement binding still includes the displaced stream.
            # Its physical final ends the retiring interval and leaves zero
            # measured consumption on that stream for the successor.
            removed_at_handoff = {
                owner for source in settlement.get('installations', ())
                for owner, _, removed, _ in source if removed == switch_date
            }
            if removed_at_handoff:
                owners = episode_owners(conn, snapshot)
                snapshot = replace(snapshot, episodes=tuple(
                    replace(episode, opening_values=episode.closing_values, readings=())
                    if (
                        episode.closing_values is not None
                        and episode.closing is not None and episode.closing.month == month
                        and owners[episode.episode_id] in removed_at_handoff
                        and episode.episode_id not in observations
                    )
                    else episode
                    for episode in snapshot.episodes
                ))
        if not observations:
            return snapshot
        episodes = []
        continuing = tuple(episode.opening for episode in snapshot.episodes if episode.episode_id in observations)
        if not continuing:
            return snapshot
        earliest_opening = min(continuing)
        for episode in snapshot.episodes:
            values = observations.get(episode.episode_id)
            if values is None:
                if month != handoff_month or episode.opening > earliest_opening:
                    episodes.append(episode)
                continue
            if month == handoff_month:
                opening = {reading.channel_id: reading for reading in episode.opening_values} | values
                episodes.append(replace(
                    episode, opening=MeterBoundary(month, episode.opening.sequence), opening_values=tuple(opening.values()),
                    readings=tuple(reading for reading in episode.readings if reading.month >= month),
                ))
            else:
                overlay = MonthlyReading(handoff_month, tuple(values.values()))
                episodes.append(replace(
                    episode, readings=tuple(reading for reading in episode.readings if reading.month != handoff_month) + (overlay,),
                ))
        return replace(snapshot, episodes=tuple(episodes))

    @staticmethod
    def _with_terminal_baselines(
        conn: sqlite3.Connection, service: ResolvedService, snapshot, month: str,
        billed: dict[str, str], skipped: dict[str, set[str]],
    ):
        overlays = {}
        for observed_month, raw in conn.execute(
            'SELECT month,payload FROM household_terminal_settlements '
            'WHERE household_id=? AND service_id=? AND month<? ORDER BY month',
            (service.service.household_id, service.service.service_id, month),
        ):
            for observation in json.loads(raw).get('observations', ()):
                if observation['stream_id'] == snapshot.stream.stream_id:
                    overlays.setdefault(observation['episode_id'], {}).setdefault(observed_month, {})[
                        observation['channel_id']
                    ] = ChannelValue(observation['channel_id'], Decimal(observation['value']))
        episodes = []
        for episode in snapshot.episodes:
            by_month = {
                reading.month: {
                    value.channel_id: value for value in reading.values
                    if reading.month <= billed.get(episode.episode_id, '')
                    or value.channel_id not in skipped.get(reading.month, ())
                }
                for reading in episode.readings
            }
            for observed_month, values in overlays.get(episode.episode_id, {}).items():
                if episode.closing is None or observed_month < episode.closing.month:
                    by_month[observed_month] = by_month.get(observed_month, {}) | values
            episodes.append(replace(episode, readings=tuple(
                MonthlyReading(key, tuple(values.values())) for key, values in sorted(by_month.items()) if values
            )))
        return HouseholdPeriods._with_handoff_baseline(conn, service, replace(snapshot, episodes=tuple(episodes)), month)

    @staticmethod
    def _resolved(conn: sqlite3.Connection, household_id: str, month: str) -> tuple[ResolvedService, ...]:
        if not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (household_id,)).fetchone():
            raise HouseholdError('Unknown household')
        return period_services(conn, household_id, month)

    def _installation_required(self, conn, snapshot, month, services):
        stream = snapshot.stream.stream_id
        episodes = period_episodes(snapshot, month)
        if not episodes:
            return (requires_legacy_installation(stream, services)
                    or requires_resumption_opening(conn, snapshot, month, services))
        if month == '0001-01' or episodes[0].opening.month == month:
            return False
        previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]
        return (not self.metering.collecting(conn, snapshot.stream.household_id, stream, previous)
                and not first_installation_binding(conn, snapshot, month))

    @staticmethod
    def _billing_baselines(conn, service, month) -> tuple[dict[str, str], dict[str, dict[str, set[str]]]]:
        # A physical observation can be a billing baseline for one consumer and
        # still be unbilled for another consumer of the same meter.
        household, identity = service.service.household_id, service.service.service_id
        history = tuple(conn.execute(
            'SELECT c.month,p.payload FROM household_charges c JOIN household_charge_provenance p '
            'USING(household_id,month,service_id) WHERE c.household_id=? AND c.service_id=? '
            'AND c.month<? AND c.calculated IS NOT NULL ORDER BY c.month',
            (household, identity, month),
        ))
        billed = {}
        for billed_month, raw in history:
            payload = json.loads(raw)
            for snapshot in payload.get('streams', ()):
                for episode in snapshot['episodes']:
                    if any(reading['month'] == billed_month for reading in episode['readings']) or (
                        episode['closing'] is not None and episode['closing']['month'] == billed_month
                    ):
                        billed[episode['episode_id']] = billed_month
        skipped = {}
        for (partial_month,) in conn.execute(
            'SELECT month FROM household_partial_periods WHERE household_id=? AND month<?',
            (household, month),
        ):
            if service_collecting(conn, household, identity, partial_month):
                prior = resolve_subscription(conn, household, identity, partial_month)
                for binding in prior.bindings:
                    skipped.setdefault(binding.stream_id, {}).setdefault(partial_month, set()).add(binding.channel_id)
        return billed, skipped

    def _billing_snapshots(self, conn, service, month, snapshots):
        household, identity = service.service.household_id, service.service.service_id
        billed, skipped = self._billing_baselines(conn, service, month)
        sources = {binding.stream_id for binding in service.bindings}
        carried = {}
        for episode_id, removal, raw in conn.execute(
            'SELECT episode_id,removed_month,final_consumers FROM household_meter_installations '
            'WHERE household_id=? AND removed_month<? AND final_consumers IS NOT NULL',
            (household, month),
        ):
            if billed.get(episode_id, '') >= removal:
                continue
            for consumer, component, stream, channel, unit in json.loads(raw):
                if consumer != identity or stream in sources or not any(
                    binding.component_key == component for binding in service.bindings
                ):
                    continue
                carried.setdefault(component, {})[stream, channel] = MeterCapability(stream, channel, unit)
                if stream in snapshots:
                    continue
                snapshot = replacement_snapshot(conn, self.metering.owned(conn, household, stream), removal)
                episode = next(e for e in snapshot.episodes if e.episode_id == episode_id)
                # Allocate the unbilled final delta to this charge. The
                # installation and its physical observation keep their dates.
                snapshots[stream] = replace(snapshot, episodes=(
                    replace(episode, closing=MeterBoundary(month, 0)),
                ))
        if carried:
            bindings = tuple(
                HouseholdComponentBinding(household, identity, component, stream, channel)
                for component, terms in carried.items() for stream, channel in terms
            )
            measured = service.measurement_bindings
            if measured is not None:
                measured = tuple(replace(
                    binding, sources=(*binding.sources, *carried.get(binding.component_key, {}).values()),
                    operation='SUM',
                ) if binding.component_key in carried else binding for binding in measured)
            service = replace(service, bindings=(*service.bindings, *bindings), measurement_bindings=measured)
        for stream, snapshot in snapshots.items():
            snapshots[stream] = self._with_terminal_baselines(conn, service, snapshot, month, billed, skipped.get(stream, {}))
        return service, snapshots

    def _editor(self, conn: sqlite3.Connection, household_id: str, month: str, reporting) -> HouseholdPeriodEditor:
        validate_month(month)
        from db_household_migration import assert_cutover, is_imported_placeholder
        assert_cutover(conn, household_id, month)
        services = self._resolved(conn, household_id, month)
        partial = conn.execute(
            'SELECT 1 FROM household_partial_periods WHERE household_id=? AND month=?', (household_id, month),
        ).fetchone() is not None
        row = conn.execute('SELECT revision FROM household_periods WHERE household_id=? AND month=?', (household_id, month)).fetchone()
        unsaved = partial or row is None or is_imported_placeholder(conn, household_id, month)
        charges = () if row is None else self._read(conn, household_id, month).charges
        settled = {r[0] for r in conn.execute(
            'SELECT service_id FROM household_terminal_settlements WHERE household_id=? AND month=?',
            (household_id, month),
        )}
        scheduled_stops = scheduled_resource_stops(conn, household_id)
        scheduled = {
            service for _, target_month, _, scope in scheduled_stops
            if target_month == month for service, _, _, _ in json.loads(scope)['services']
        }
        if unsaved:
            charged = {charge.service_id for charge in charges}
            services = tuple(s for s in services if s.service.service_id not in settled | scheduled | charged)
        pending_by_stream = {}
        if unsaved:
            today = terminal_today(self.households._desktop_clock)
            for stream in {binding.stream_id for service in services for binding in service.bindings}:
                pending_by_stream[stream] = pending_terminal_settlements(conn, household_id, stream, today)
        streams = tuple(
            replacement_snapshot(conn, self.metering.owned(conn, household_id, stream), month)
            for stream in sorted({b.stream_id for s in services for b in s.bindings})
        )
        quantities = []
        for service in services:
            service_id = service.service.service_id
            keys = {c.key for c in service.plan.components if c.kind == ChargeKind.QUANTITY} if service.plan else set()
            if unsaved:
                _, values = read_quantity_defaults(conn, household_id, service_id)
            else:
                values = tuple(NamedValue(r[0], Decimal(r[1])) for r in conn.execute('SELECT component_key,value FROM household_charge_inputs WHERE household_id=? AND month=? AND service_id=? ORDER BY component_key', (household_id, month, service_id)))
            quantities.append(HouseholdServiceQuantities(service_id, tuple(v for v in values if v.key in keys)))
        blockers = tuple(
            (snapshot.stream.stream_id, terminal)
            for snapshot in streams
            if unsaved and (terminal := terminal_month_before_write(conn, snapshot, month)) is not None
        )
        if unsaved:
            active = {s.service.service_id for s in services}
            predecessor_by_successor = {
                successor: retiring for successor, retiring in conn.execute(
                    'SELECT successor_service_id,retiring_service_id FROM household_provider_handoffs '
                    'WHERE household_id=? AND month<=?', (household_id, month),
                ) if successor in active
            }
            blockers = tuple(sorted(set(blockers) | {
                (snapshot.stream.stream_id, pending.month)
                for snapshot in streams
                for pending in pending_by_stream[snapshot.stream.stream_id]
                if (
                    (pending.month < month and pending.service.service.service_id in active)
                    or (pending.month <= month and pending.service.service.service_id in predecessor_by_successor.values())
                )
                and any(
                    source.snapshot.stream.stream_id == snapshot.stream.stream_id
                    and any(episode.episode_id in source.episode_ids for episode in period_episodes(snapshot, month))
                    for source in pending.sources
                )
            }))
            blockers = tuple(sorted(set(blockers) | {
                (stream, target_month)
                for _, target_month, _, scope in scheduled_stops if target_month < month
                for service, sources in json.loads(scope)['sources'] if service in active
                for stream, _ in sources
            }))
        installation_blockers = tuple(
            snapshot.stream.stream_id for snapshot in streams
            if unsaved and self._installation_required(conn, snapshot, month, services)
        )
        pending = tuple(
            (snapshot.stream.stream_id, endpoint)
            for snapshot in streams
            for endpoint in calculate_monthly_consumption(
                snapshot.stream, snapshot.episodes, month, allow_reporting_gaps=True,
            ).missing_endpoints
        ) if unsaved else ()
        revision = None if row is None else row[0]
        return self._with_reporting(HouseholdPeriodEditor(
            household_id, month, services, streams, None if unsaved else revision, tuple(quantities), blockers,
            saved_charges=charges, partial=partial, saved_period_revision=revision,
            pending_readings=pending, installation_blockers=installation_blockers,
            tariff_reading_roles=tuple(
                (service.service.service_id, _tariff_reading_roles(conn, service.plan.plan_id))
                for service in services if service.effective_catalog_service_id is not None and service.plan is not None
            ),
        ), reporting)

    @staticmethod
    def _with_reporting(editor, reporting):
        is_open = editor.month == reporting.month
        return replace(
            editor, open_month=reporting.month,
            opening_date=reporting.opening_date,
            opening_arrived=is_open and reporting.today >= reporting.opening_date,
            service_dates=tuple(sorted(reporting.service_dates.items())) if is_open else (),
            stream_dates=tuple(sorted(reporting.stream_dates.items())) if is_open else (),
            eligible_services=tuple(sorted(key for key in reporting.service_dates if reporting.service_eligible(key))) if is_open else (),
            eligible_streams=tuple(sorted(key for key in reporting.stream_dates if reporting.stream_eligible(key))) if is_open else (),
        )

    def editor(self, household_id: str, month: str) -> HouseholdPeriodEditor:
        with self.households.transaction(write=True) as conn:
            reporting = self.households.reporting_month_in(conn, household_id)
            return self._editor(conn, household_id, month, reporting)

    def reading_editor(self, household_id: str, month: str | None, *, amend: bool) -> HouseholdPeriodEditor:
        with self.households.transaction(write=True) as conn:
            reporting = self.households.reporting_month_in(conn, household_id)
            return self._reading_editor(conn, household_id, reporting.month if month is None else month, amend, reporting)

    def _reading_editor(self, conn, household_id, month, amend, reporting):
        from db_household_migration import (
            household_cutover_month,
            is_imported_placeholder,
        )

        validate_month(month)
        period = conn.execute(
            'SELECT revision FROM household_periods WHERE household_id=? AND month=?',
            (household_id, month),
        ).fetchone()
        cutoff = household_cutover_month(conn, household_id)
        historical = cutoff is not None and month < cutoff
        is_open = month == reporting.month and not historical
        if period is not None and not is_imported_placeholder(conn, household_id, month):
            saved = self._read(conn, household_id, month)
            if not is_open or not saved.partial or amend:
                editor = self._saved_editor(conn, household_id, month, historical=historical, reporting=reporting)
                if not is_open or not saved.partial or editor.saved_readings:
                    return editor
        if not is_open:
            reason = ('За цей місяць немає підтверджених збережених показників' if historical else
                      'Місяць закритий для подання показників' if month < reporting.month else
                      'Місяць для подання показників ще не відкрився')
            return self._with_reporting(
                HouseholdPeriodEditor(household_id, month, (), (), None, (), unavailable_reason=reason), reporting,
            )
        return self._editor(conn, household_id, month, reporting)

    def _saved_editor(self, conn, household, month, *, historical, reporting):
        snapshot = self._read(conn, household, month)
        terminals = {
            service: json.loads(data) for service, data in conn.execute(
                'SELECT service_id,payload FROM household_terminal_settlements WHERE household_id=? AND month=?',
                (household, month),
            )
        }
        streams = {}
        reading_groups = {}
        pending_blockers = set()
        charges = _saved_charge_order(snapshot.charges)
        for charge in charges:
            for kind, reading in self._charge_readings(conn, charge, terminals.get(charge.service_id), streams):
                identity = (reading.stream_id, reading.episode_id, reading.channel_id, kind)
                previous = reading_groups.get(identity)
                if previous is not None:
                    reading = replace(
                        previous, service_ids=(*previous.service_ids, charge.service_id),
                        lock_reason=previous.lock_reason or reading.lock_reason or (
                            'Збережені джерела містять різні значення' if previous.value != reading.value else None
                        ),
                    )
                reading_groups[identity] = reading
        if snapshot.partial and not historical:
            pending = self._editor(conn, household, month, reporting)
            pending_blockers = dict(pending.terminal_blockers).keys() | set(pending.installation_blockers)
            for state in pending.streams:
                stream = state.stream.stream_id
                self._reading_stream(conn, household, stream, streams)
                for episode in period_episodes(state, month):
                    for reading in episode.readings:
                        if reading.month != month:
                            continue
                        for value in reading.values:
                            key = stream, episode.episode_id, value.channel_id, 'ordinary'
                            if key in reading_groups:
                                continue
                            channel = next(c for c in state.stream.channels if c.channel_id == value.channel_id)
                            reading_groups[key] = HouseholdSavedReading(
                                stream, episode.episode_id, value.channel_id, channel.role, channel.unit,
                                value.value, (), 'ordinary',
                            )
        saved_accounts = {charge.service_id: charge.account_id for charge in snapshot.charges}
        unbilled = ()
        if not historical and reading_groups:
            unbilled = tuple(
                resolve_subscription(conn, household, service, month)
                for service, in conn.execute(
                    'SELECT service_id FROM household_services WHERE household_id=? ORDER BY service_id', (household,),
                )
                if service not in saved_accounts and service_collecting(conn, household, service, month)
            )
        readings = []
        for reading in reading_groups.values():
            reason = reading.lock_reason
            if reason is None and month != reporting.month:
                reason = 'Місяць закритий для виправлення показників'
            if (reason is None and reading.episode_id is not None
                    and not reporting.stream_eligible(reading.stream_id)
                    and (reporting.service_dates or reporting.today < reporting.opening_date)):
                reason = 'Показник ще недоступний для подання'
            if reason is None and snapshot.partial and not reading.service_ids and reading.episode_id is not None:
                if reading.stream_id in pending_blockers:
                    reason = 'Спочатку підтвердьте кінцеві або початкові показники лічильника'
                else:
                    try:
                        assert_monthly_endpoint_mutable(conn, streams[reading.stream_id], reading.episode_id, month, ())
                    except HouseholdError as error:
                        reason = str(error)
            dependent_accounts = {service: saved_accounts[service] for service in reading.service_ids}
            dependent_accounts.update(
                (service.service.service_id, service.assignment.account_id) for service in unbilled
                if any((binding.stream_id, binding.channel_id) == (reading.stream_id, reading.channel_id)
                       for binding in service.bindings)
            )
            if reason is None:
                for service, account in dependent_accounts.items():
                    try:
                        assert_reading_account_mutable(conn, household, month, service, account)
                    except HouseholdError as error:
                        reason = str(error)
                        break
                if reason is None and self._later_reading_dependency(conn, household, month, reading):
                    reason = 'Показник використано в нарахуванні за наступний місяць'
            readings.append(replace(reading, lock_reason=reason, dependent_accounts=tuple(dependent_accounts.items())))
        unavailable = None
        if not readings:
            unavailable = ('За цей місяць немає підтверджених збережених показників' if historical else
                           'За цей місяць немає збережених показників для виправлення')
        return self._with_reporting(HouseholdPeriodEditor(
            household, month, (), (), snapshot.revision, (),
            saved_readings=tuple(readings), saved_charges=charges,
            stream_revisions=tuple(sorted((stream, state.revision) for stream, state in streams.items() if state)),
            unavailable_reason=unavailable, partial=snapshot.partial, saved_period_revision=snapshot.revision,
        ), reporting)

    def _reading_stream(self, conn, household, stream, streams):
        if stream not in streams:
            try:
                streams[stream] = self.metering.owned(conn, household, stream)
            except (HouseholdError, MeteringStorageError):
                streams[stream] = None
        return streams[stream]

    def _charge_readings(self, conn, charge, terminal, streams):
        payload = json.loads(charge.provenance)
        month = charge.month
        household = charge.household_id
        service = (charge.service_id,)
        invalid = 'Не вдалося підтвердити джерело збереженого показника'
        if payload.get('source_kind') == 'legacy_import':
            for source in imported_reading_sources(conn, charge):
                stream = source.stream_id
                channel = source.channel_id
                episode_id = source.episode_id
                baseline = source.has_baseline
                state = self._reading_stream(conn, household, stream, streams) if stream else None
                reason = invalid
                if state is not None and channel in {item.channel_id for item in state.stream.channels}:
                    candidates = tuple(episode for episode in state.episodes
                                       if any(r.month == month and ChannelValue(channel, source.value) in r.values
                                              for r in episode.readings))
                    if len(candidates) == 1 and (episode_id is None or candidates[0].episode_id == episode_id):
                        episode_id = candidates[0].episode_id
                        baseline = baseline or source.historical_episode or source.existing_stream
                        reason = None
                    elif not source.existing_stream and not source.historical_episode and episode_id is None:
                        reason = None
                if reason is None and not baseline:
                    reason = 'Немає підтвердженого попереднього показника'
                yield 'ordinary', HouseholdSavedReading(
                    stream or charge.service_id, episode_id, channel or source.source_key,
                    source.label, source.unit, source.value, service, 'ordinary', reason, source.cutover_opening_month,
                )
            return

        bindings = payload.get('bindings', ())
        bound = {(b['stream_id'], b['channel_id']) for b in bindings}
        tariff_roles = payload.get('catalogue_reading_roles')
        captions = {}
        if tariff_roles:
            roles = {role['role_key']: role for role in tariff_roles}
            component_roles = {c['key']: c['channel_key'] for c in payload['plan']['components']}
            captions = {
                (b['stream_id'], b['channel_id']): roles[component_roles[b['component_key']]]
                for b in bindings
            }
        observation_kinds = {
            (item['stream_id'], item['episode_id'], item['channel_id']): item.get('observation_kind', 'dated')
            for item in (terminal or {}).get('observations', ())
        }
        for saved in payload.get('streams', ()):
            stream = saved['stream']['stream_id']
            state = self._reading_stream(conn, household, stream, streams)
            owners = episode_owners(conn, state) if state else {}
            for episode in saved['episodes']:
                episode_id = episode['episode_id']
                current = next((r['values'] for r in episode['readings'] if r['month'] == month), None)
                closing = episode['closing']
                kind = 'ordinary'
                if closing and closing['month'] == month:
                    current = episode['closing_values']
                    kind = 'physical'
                if current is None:
                    continue
                channels = {c['channel_id']: c for c in saved['stream']['channels']}
                if captions:
                    current = sorted(current, key=lambda value: int(channels[value['channel_id']]['role']))
                for endpoint in current:
                    channel = endpoint['channel_id']
                    if (stream, channel) not in bound:
                        continue
                    value = Decimal(endpoint['value'])
                    source_kind = observation_kinds.get((stream, episode_id, channel), kind)
                    if source_kind == 'physical':
                        reason = 'Це кінцевий показник фізичного лічильника'
                    elif source_kind == 'dated':
                        reason = 'Це кінцевий показник за окремою датою'
                    elif self._ordinary_reading_matches(conn, state, owners, month, episode_id, channel, value):
                        reason = None
                    else:
                        reason = invalid
                    role = channels[channel]['role'] or 'Канал'
                    label = {'main': 'Основний', 'day': 'День', 'night': 'Ніч'}.get(role, role)
                    unit = channels[channel]['unit']
                    if caption := captions.get((stream, channel)):
                        label, unit = caption['title'], caption['unit']
                    yield source_kind, HouseholdSavedReading(
                        stream, episode_id, channel, label, unit, value, service, source_kind, reason,
                        tariff_caption=caption is not None,
                    )

    @staticmethod
    def _ordinary_reading_matches(conn, state, owners, month, episode_id, channel, value):
        if state is None:
            return False
        episode = next((item for item in state.episodes if item.episode_id == episode_id), None)
        if episode is None:
            return False
        expected = ChannelValue(channel, value)
        if any(r.month == month and expected in r.values for r in episode.readings):
            return True
        owner = owners[episode_id]
        physical = conn.execute(
            'SELECT removed_month FROM household_meter_installations WHERE episode_id=?',
            (owner,),
        ).fetchone()
        return (episode.closing is not None and episode.closing.month == month
                and expected in (episode.closing_values or ())
                and (physical is None or physical[0] is None or physical[0] > month))

    def _later_reading_dependency(self, conn, household, month, reading):
        # A frozen same-episode baseline is the most recent earlier endpoint for that channel.
        for later, service, raw in conn.execute(
            'SELECT month,service_id,payload FROM household_charge_provenance '
            'WHERE household_id=? AND month>? ORDER BY month', (household, month),
        ):
            payload = json.loads(raw)
            if payload.get('source_kind') == 'legacy_import':
                charge = next(item for item in self._read(conn, household, later).charges
                              if item.service_id == service)
                if any(source.stream_id == reading.stream_id and source.channel_id == reading.channel_id
                       and source.baseline_month == month
                       for source in imported_reading_sources(conn, charge)):
                    return True
                continue
            if not any((b['stream_id'], b['channel_id']) == (reading.stream_id, reading.channel_id)
                       for b in payload.get('bindings', ())):
                continue
            for stream in payload.get('streams', ()):
                if stream['stream']['stream_id'] != reading.stream_id:
                    continue
                for episode in stream['episodes']:
                    closing = episode['closing']
                    if closing is not None and closing['month'] < later:
                        continue
                    earlier = [r['month'] for r in episode['readings'] if r['month'] < later
                               and any(v['channel_id'] == reading.channel_id for v in r['values'])]
                    if reading.cutover_opening_month == episode['opening']['month'] and not earlier:
                        if any(v['channel_id'] == reading.channel_id and Decimal(v['value']) == reading.value
                               for v in episode['opening_values']):
                            return True
                    if episode['episode_id'] != reading.episode_id or max(earlier, default=None) != month:
                        continue
                    terminal = conn.execute(
                        'SELECT payload FROM household_terminal_settlements WHERE household_id=? '
                        'AND month=? AND service_id=?', (household, month, service),
                    ).fetchone()
                    if terminal is None or not any(
                        item['stream_id'] == reading.stream_id
                        and item['episode_id'] == reading.episode_id and item['channel_id'] == reading.channel_id
                        and item.get('observation_kind') == 'dated'
                        for item in json.loads(terminal[0]).get('observations', ())
                    ):
                        return True
        return False

    @staticmethod
    def definition(resolved: ResolvedService) -> UtilityDefinition:
        service = resolved.service
        if resolved.assignment.billing_method == 'monthly_amount':
            return UtilityDefinition(service.service_id, service.title, BillingMode.BILLED_ONLY, account_key=resolved.assignment.account_id, household_id=service.household_id)
        if resolved.plan is None:
            raise HouseholdError('Service configuration requires a tariff plan')
        if resolved.effective_catalog_service_id is not None or service.preset_key is None or resolved.plan.structure_signature.startswith('utility:'):
            return UtilityDefinition(service.service_id, service.title, BillingMode.METERED, account_key=resolved.assignment.account_id, components=resolved.plan.components, household_id=service.household_id)
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        return UtilityDefinition(service.service_id, service.title, BillingMode(preset.catalog_mode), account_key=resolved.assignment.account_id,
                                 channels=tuple(MeterChannelDefinition(c.key, c.title, c.unit, c.show_unit) for c in preset.channels),
                                 components=resolved.plan.components, preset_key=preset.key, preset_version=preset.version, household_id=service.household_id)

    def definitions(self, household_id: str, month: str) -> tuple[UtilityDefinition, ...]:
        with self.households.transaction() as conn:
            return tuple(self.definition(s) for s in self._resolved(conn, household_id, month))

    @staticmethod
    def _account_text(conn: sqlite3.Connection, supplier_account: str | None) -> str | None:
        if supplier_account is None:
            return None
        row = conn.execute('SELECT account_number FROM metering_supplier_accounts WHERE supplier_account_id=?', (supplier_account,)).fetchone()
        return None if row is None else str(row[0])

    def amend(self, expected: HouseholdPeriodEditor, readings: tuple[HouseholdStreamInput, ...]) -> HouseholdPeriodSnapshot:
        from db_household_migration import (
            household_cutover_month,
            is_imported_placeholder,
        )

        household, month = expected.household_id, expected.month
        with self.households.transaction(write=True) as conn:
            reporting = self._require_open(conn, household, month)
            if expected.period_revision is None or is_imported_placeholder(conn, household, month):
                raise HouseholdError('No saved readings to amend')
            cutover = household_cutover_month(conn, household)
            fresh = self._saved_editor(
                conn, household, month, historical=cutover is not None and month < cutover, reporting=reporting,
            )
            if expected != fresh:
                raise HouseholdConflictError('Saved readings or dependencies changed')
            eligible = {(r.stream_id, r.episode_id or '', r.channel_id): r for r in fresh.saved_readings
                        if r.observation_kind == 'ordinary' and r.lock_reason is None}
            changed = {}
            seen = set()
            for endpoint in readings:
                identity = endpoint.stream_id, endpoint.episode_id
                if endpoint.month not in (None, month) or identity in seen or not endpoint.values:
                    raise HouseholdError('Unexpected saved endpoint')
                seen.add(identity)
                channels = set()
                for value in endpoint.values:
                    reading = eligible.get((*identity, value.channel_id))
                    if (reading is None or value.channel_id in channels or not isinstance(value.value, Decimal)
                            or not value.value.is_finite() or value.value < 0):
                        raise HouseholdError('Invalid or locked saved reading')
                    channels.add(value.channel_id)
                    if value.value != reading.value:
                        changed[reading] = value.value
            if changed:
                affected = tuple(
                    charge for charge in fresh.saved_charges
                    if any(charge.service_id in r.service_ids for r in changed)
                )
                self._amend_streams(conn, household, month, changed)
                if affected:
                    with charge_write_scope(conn, 'correction', tuple(
                        (household, month, charge.service_id) for charge in affected
                    )):
                        for charge in affected:
                            self._amend_charge(conn, charge, {
                                r: value for r, value in changed.items() if charge.service_id in r.service_ids
                            })
                conn.execute('UPDATE household_periods SET revision=revision+1 WHERE household_id=? AND month=?',
                             (household, month))
            self._revalidate_reporting(conn, household, month, fresh)
            return self._read(conn, household, month)

    def _require_open(self, conn, household, month):
        reporting = self.households.reporting_month_in(conn, household)
        if reporting.month != month:
            raise HouseholdError('Місяць недоступний для подання або виправлення показників')
        return reporting

    def _revalidate_reporting(self, conn, household, month, expected):
        reporting = self._require_open(conn, household, month)
        after = self._with_reporting(expected, reporting)
        if after != expected:
            raise HouseholdConflictError('Доступність показників змінилася')

    def _amend_streams(self, conn, household, month, changed):
        streams = {}
        for reading, value in changed.items():
            streams.setdefault(reading.stream_id, []).append((reading, value))
        terminal_rows = tuple(conn.execute(
            'SELECT service_id,payload FROM household_terminal_settlements WHERE household_id=? AND month=?',
            (household, month),
        ))
        terminals = {service: json.loads(payload) for service, payload in terminal_rows}
        updated_terminals = set()
        for stream, changes in streams.items():
            snapshot = self.metering.owned(conn, household, stream)
            for reading, value in changes:
                episode_id, channel = reading.episode_id, reading.channel_id
                if episode_id is not None:
                    day = month + '-32'
                    for service, terminal in terminals.items():
                        for observed in terminal['observations']:
                            if (observed['stream_id'], observed['episode_id'], observed['channel_id']) != (stream, episode_id, channel):
                                continue
                            if observed.get('observation_kind') == 'ordinary':
                                observed['value'] = str(value)
                                day = observed['date']
                                updated_terminals.add(service)
                            if observed.get('ordinary_value') is not None:
                                observed['ordinary_value'] = str(value)
                                updated_terminals.add(service)
                    for service in updated_terminals:
                        conn.execute(
                            'UPDATE household_terminal_settlements SET payload=? WHERE household_id=? AND month=? AND service_id=?',
                            (json.dumps(terminals[service], sort_keys=True, separators=(',', ':')), household, month, service),
                        )
                    assert_dated_observation_order(conn, household, stream, episode_id, day, (ChannelValue(channel, value),))
                    self._amend_episode_value(conn, episode_id, channel, month, reading.value, value, ('monthly', 'closing'))
                if reading.cutover_opening_month is not None:
                    candidates = tuple(e for e in snapshot.episodes if e.opening.month == reading.cutover_opening_month
                                       and ChannelValue(channel, reading.value) in e.opening_values)
                    if len(candidates) != 1:
                        raise HouseholdConflictError('Confirmed continuation opening changed')
                    self._amend_episode_value(
                        conn, candidates[0].episode_id, channel, reading.cutover_opening_month,
                        reading.value, value, ('opening',),
                    )
            candidate = SQLiteMetering._load(conn, stream)
            SQLiteMetering._advance(conn, SQLiteMetering._candidate(candidate, candidate.episodes, month))

    @staticmethod
    def _amend_episode_value(conn, episode, channel, month, before, after, kinds):
        key = episode, month, channel
        matches = tuple((kind, raw) for kind, raw in conn.execute(
            'SELECT kind,value FROM metering_episode_values WHERE episode_id=? AND month=? AND channel_id=?', key,
        ) if kind in kinds and Decimal(raw) == before)
        if len(matches) != 1:
            raise HouseholdConflictError('Saved endpoint changed')
        conn.execute(
            'UPDATE metering_episode_values SET value=? WHERE episode_id=? AND month=? AND channel_id=? AND kind=?',
            (str(after), *key, matches[0][0]),
        )

    def _amend_charge(self, conn, charge, changes):
        identity = charge.household_id, charge.month, charge.service_id
        payload = json.loads(charge.provenance)
        if payload.get('source_kind') == 'legacy_import':
            from adapters.household_migration_history import amend_imported_history
            quantities = amend_imported_history(conn, charge, payload, changes)
        else:
            quantities = self._amend_native_history(charge, payload, changes)
        if charge.calculated is not None:
            total = Decimal(0)
            segments = {}
            for index, line in enumerate(charge.lines):
                if (line.component_key in quantities and line.kind is ChargeKind.METERED
                        and line.interval_start is not None and line.interval_end is not None):
                    days = (date.fromisoformat(line.interval_end) - date.fromisoformat(line.interval_start)).days + 1
                    segments.setdefault(line.component_key, []).append((index, days, line.rate))
            split = {}
            for component, items in segments.items():
                component_days = sum(days for _, days, _ in items)
                amounts = split_component_amounts(
                    quantities[component], [(days, rate) for _, days, rate in items], component_days,
                )
                for (index, days, _), amount in zip(items, amounts, strict=True):
                    split[index] = quantities[component] * Decimal(days) / Decimal(component_days), amount
            for index, line in enumerate(charge.lines):
                if line.component_key not in quantities or line.kind is not ChargeKind.METERED:
                    total += line.amount
                    continue
                quantity = quantities[line.component_key]
                if index in split:
                    quantity, amount = split[index]
                else:
                    amount = (quantity * line.rate).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
                total += amount
                conn.execute('UPDATE household_charge_lines SET quantity=?,amount=? WHERE household_id=? AND month=? AND service_id=? AND line_index=?',
                             (str(quantity), str(amount), *identity, index))
            calculated = str(total)
        else:
            calculated = None
        conn.execute('UPDATE household_charges SET calculated=?,revision=revision+1 WHERE household_id=? AND month=? AND service_id=?',
                     (calculated, *identity))
        conn.execute('UPDATE household_charge_provenance SET payload=? WHERE household_id=? AND month=? AND service_id=?',
                     (json.dumps(payload, sort_keys=True, separators=(',', ':')), *identity))

    @staticmethod
    def _amend_native_history(charge, payload, changes):
        deltas = {}
        for reading, value in changes.items():
            saved = next(s for s in payload['streams'] if s['stream']['stream_id'] == reading.stream_id)
            episode = next(e for e in saved['episodes'] if e['episode_id'] == reading.episode_id)
            if episode['closing'] and episode['closing']['month'] == charge.month:
                endpoints = episode['closing_values']
            else:
                endpoints = next(r['values'] for r in episode['readings'] if r['month'] == charge.month)
            endpoint = next(v for v in endpoints if v['channel_id'] == reading.channel_id)
            endpoint['value'] = str(value)
            for component in {b['component_key'] for b in payload['bindings']
                              if (b['stream_id'], b['channel_id']) == (reading.stream_id, reading.channel_id)}:
                deltas[component] = deltas.get(component, Decimal(0)) + value - reading.value
        quantities = {}
        for item in payload['metered_quantities']:
            if item['key'] in deltas and item['value'] is not None:
                quantity = Decimal(item['value']) + deltas[item['key']]
                if quantity < 0:
                    raise HouseholdError('Invalid corrected consumption')
                quantities[item['key']] = quantity
                item['value'] = str(quantity)
        return quantities

    def save(self, expected: HouseholdPeriodEditor, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot:
        household, month = expected.household_id, expected.month
        with self.households.transaction(write=True) as conn:
            reporting = self._require_open(conn, household, month)
            fresh = self._editor(conn, household, month, reporting)
            if fresh != expected:
                raise HouseholdConflictError('Month configuration or readings changed')
            if expected.period_revision is not None:
                raise HouseholdError('Month is already saved; snapshots are immutable')
            by_service = {i.service_key: i for i in inputs}
            if len(by_service) != len(inputs) or by_service.keys() - {s.service.service_id for s in fresh.services}:
                raise HouseholdError('Duplicate or inactive service input')
            unsupported = {
                service.service.service_id for service in fresh.services if self._requires_quantity_plan_replacement(service)
            }
            if unsupported & by_service.keys():
                raise HouseholdError('Service configuration requires replacement of the quantity plan')
            for period_input in inputs:
                if period_input.readings or period_input.quantities:
                    raise HouseholdError('Use explicit stream endpoints')
                if period_input.billed is not None and period_input.billed.value is not None:
                    billed = period_input.billed.value
                    if not isinstance(billed, Decimal):
                        raise HouseholdError('Invalid supplier amount')
                    BilledUpdate(period_input.service_key, billed).validate()
                    if period_input.service_key not in fresh.eligible_services:
                        raise HouseholdError('Supplier amount is not yet eligible')
            if len({(r.stream_id, r.episode_id) for r in readings}) != len(readings):
                raise HouseholdError('Duplicate stream endpoint')
            streams = {
                s.stream.stream_id: self.metering.owned(conn, household, s.stream.stream_id)
                for s in fresh.streams
            }
            if {r.stream_id for r in readings} - streams.keys():
                raise HouseholdError('Inactive or foreign stream endpoint')
            terminal_blocked = dict(fresh.terminal_blockers)
            blocked = terminal_blocked.keys() | set(fresh.installation_blockers)
            if any(r.month not in (None, month) for r in readings):
                raise HouseholdError('Only target-month endpoints are accepted')
            changed = False
            correction_editor = None
            for endpoint in readings:
                snapshot = streams[endpoint.stream_id]
                if endpoint.stream_id in terminal_blocked:
                    raise HouseholdError(f'Complete prior final readings for {terminal_blocked[endpoint.stream_id]}')
                if endpoint.stream_id not in fresh.eligible_streams or endpoint.stream_id in blocked:
                    raise HouseholdError('Stream endpoint is not currently eligible')
                reading_month = endpoint.month or month
                terminal = terminal_month_before_write(conn, snapshot, reading_month, endpoint.episode_id)
                if terminal is not None:
                    raise HouseholdError(f'Complete final readings for {terminal} before continuing collection')
                if (ended_canonical_stream(conn, endpoint.stream_id, reading_month)
                        and not self.metering.collecting(conn, household, endpoint.stream_id, reading_month)):
                    raise HouseholdError('Inactive stream endpoint')
                episode = next((e for e in snapshot.episodes if e.episode_id == endpoint.episode_id), None)
                if episode is None or episode not in period_episodes(snapshot, month) or (
                    episode.closing is not None and episode.closing.month == month
                ):
                    raise HouseholdError('Inactive episode endpoint')
                existing = next((r.values for r in episode.readings if r.month == month), ())
                saved = {value.channel_id: value for value in existing}
                supplied = {value.channel_id: value for value in endpoint.values}
                channels = {channel.channel_id for channel in snapshot.stream.channels}
                if (not supplied or len(supplied) != len(endpoint.values) or supplied.keys() - channels
                        or any(not isinstance(value.value, Decimal) or not value.value.is_finite() or value.value < 0
                               for value in supplied.values())):
                    raise HouseholdError('Invalid endpoint values')
                if any(key in saved and supplied[key] != saved[key] for key in supplied):
                    if correction_editor is None:
                        correction_editor = self._saved_editor(conn, household, month, historical=False, reporting=reporting)
                    editable = {
                        r.channel_id for r in correction_editor.saved_readings
                        if (r.stream_id, r.episode_id) == (endpoint.stream_id, endpoint.episode_id)
                        and r.observation_kind == 'ordinary' and r.lock_reason is None and not r.service_ids
                    }
                    if any(key in saved and supplied[key] != saved[key] and key not in editable for key in supplied):
                        raise HouseholdError('Invalid or locked saved reading')
                values = tuple((saved | supplied).values())
                assert_monthly_endpoint_mutable(conn, snapshot, endpoint.episode_id, reading_month, values)
                if saved | supplied != saved:
                    self.metering.record_installations(conn, snapshot)
                    streams[endpoint.stream_id] = SQLiteMetering._save_monthly_reading(
                        conn, endpoint.stream_id, endpoint.episode_id, MonthlyReading(month, values), snapshot.revision,
                    )
                    changed = True
            ready = []
            for service in fresh.services:
                identity = service.service.service_id
                if identity in unsupported:
                    continue
                period_input = by_service.get(identity, UtilityPeriodInput(identity))
                required = {binding.stream_id for binding in service.bindings}
                if blocked & required:
                    if period_input.billed is not None and period_input.billed.value is not None:
                        raise HouseholdError('Supplier amount requires available meter readings')
                    continue
                if service.assignment.billing_method == 'monthly_amount':
                    if period_input.billed is None or period_input.billed.value is None:
                        continue
                service, snapshots = self._billing_snapshots(conn, service, month, {
                    key: replacement_snapshot(conn, streams[key], month) for key in required
                })
                consumptions = {
                    stream: calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month, allow_reporting_gaps=True)
                    for stream, snapshot in snapshots.items()
                }
                if any(c.missing_endpoints for c in consumptions.values()):
                    if period_input.billed is not None and period_input.billed.value is not None:
                        raise HouseholdError('Supplier amount requires complete meter readings')
                    continue
                installed = {stream for stream in required if period_episodes(snapshots[stream], month)}
                components = service.plan.components if service.plan else ()
                required_components = {c.key for c in components if c.kind == ChargeKind.METERED}
                if installed and (installed != required or required_components - {b.component_key for b in service.bindings}):
                    if period_input.billed is not None and period_input.billed.value is not None:
                        raise HouseholdError('Supplier amount requires all meter sources')
                    continue
                if not installed.intersection(fresh.eligible_streams) and identity not in fresh.eligible_services:
                    continue
                ready.append((service, period_input, snapshots, consumptions))
            from db_household_migration import is_imported_placeholder
            if fresh.saved_period_revision is not None or is_imported_placeholder(conn, household, month):
                conn.execute('UPDATE household_periods SET revision=revision+1 WHERE household_id=? AND month=?', (household, month))
            else:
                conn.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', (household, month))
            identities = set()
            finished = set()
            for service, period_input, snapshots, consumptions in ready:
                identity = (household, month, service.service.service_id)
                with charge_write_scope(conn, 'period_save', (identity,)):
                    try:
                        self._save_charge(conn, service, month, period_input, snapshots, consumptions)
                    except UnavailablePricingError:
                        if identity[2] in by_service:
                            raise
                        continue
                identities.add(identity)
                finished.update(binding.stream_id for binding in service.bindings)
            if not changed and not identities and (fresh.services or reporting.today < reporting.opening_date):
                if terminal_blocked:
                    months = ', '.join(sorted(set(terminal_blocked.values())))
                    raise HouseholdError(f'Complete prior final readings for {months} before continuing collection')
                if fresh.installation_blockers:
                    raise HouseholdError('Stream requires a confirmed installation or resumption opening')
                raise HouseholdError('No eligible readings or charges to save')
            if len(identities) < len(fresh.services):
                conn.execute('INSERT OR IGNORE INTO household_partial_periods VALUES (?,?)', (household, month))
            else:
                conn.execute('DELETE FROM household_partial_periods WHERE household_id=? AND month=?', (household, month))
            # Endpoint closure is transactionally part of the final active save.
            unfinished = {binding.stream_id for service in fresh.services
                          if (household, month, service.service.service_id) not in identities for binding in service.bindings}
            for stream_id in sorted((finished - unfinished) & streams.keys()):
                if not period_episodes(streams[stream_id], month):
                    continue
                if not self.metering.collecting(conn, household, stream_id, next_month(month)):
                    episodes = streams[stream_id].episodes
                    if (episodes and episodes[-1].opening.month > month
                            and any(e.closing is not None and e.closing.month == month for e in episodes)):
                        continue
                    self.metering.close_dormant(conn, household, stream_id, month)
                else:
                    conn.execute('INSERT INTO household_stream_collection(stream_id,household_id,last_active_month) VALUES (?,?,?) ON CONFLICT(stream_id) DO UPDATE SET last_active_month=max(last_active_month,excluded.last_active_month),dormant_after_month=NULL,revision=revision+1', (stream_id, household, month))
            result = self._read(conn, household, month)
            self._revalidate_reporting(conn, household, month, fresh)
        return result

    @staticmethod
    def _requires_quantity_plan_replacement(service: ResolvedService) -> bool:
        return service.assignment.billing_method == 'legacy_quantity' or (
            service.plan is not None and any(component.kind == ChargeKind.QUANTITY for component in service.plan.components)
        )

    def _save_charge(
        self, conn, resolved, month, period_input, snapshots, consumptions, *, terminal_date=None, agreement_interval=None,
    ):
        if agreement_interval is None:
            agreement_interval = self._successor_interval(conn, resolved, month)
        service = resolved.service
        household, identity = service.household_id, service.service_id
        method = resolved.assignment.billing_method
        catalog_id = resolved.effective_catalog_service_id
        if catalog_id is None and method == 'monthly_amount' and resolved.plan is None:
            catalog_id = service.catalog_service_id
        if self._requires_quantity_plan_replacement(resolved):
            raise HouseholdError('Service configuration requires replacement of the quantity plan')
        if method == 'monthly_amount':
            validate_monthly_amount(period_input)
        if period_input.readings:
            raise HouseholdError('Use explicit stream endpoints')
        if len({q.key for q in period_input.quantities}) != len(period_input.quantities):
            raise HouseholdError('Duplicate quantity')
        metered = []
        quantities = {}
        for binding in resolved.bindings:
            consumption = consumptions[binding.stream_id]
            channel = next(c for c in consumption.channels if c.channel_id == binding.channel_id)
            installed = bool(period_episodes(snapshots[binding.stream_id], month))
            quantities[binding.stream_id, binding.channel_id] = channel.quantity if installed else None
        if resolved.measurement_bindings is not None:
            metered = [NamedValue(b.component_key, aggregate_measurement(b, quantities)) for b in resolved.measurement_bindings]
        else:
            grouped = {}
            for binding in resolved.bindings:
                grouped.setdefault(binding.component_key, []).append(quantities[binding.stream_id, binding.channel_id])
            metered = [NamedValue(key, None if None in values else sum(values, Decimal(0)))
                       for key, values in grouped.items()]
        expected_metered = {component.key for component in resolved.plan.components
                            if component.kind == ChargeKind.METERED} if resolved.plan else set()
        complete = expected_metered == {q.key for q in metered} and all(q.value is not None for q in metered)
        calculation = calculate_utility_period(month, self.definition(resolved), period_input, metered_quantities=tuple(metered),
                                               agreement_interval=agreement_interval) if complete else None
        if not complete and any(c.missing_endpoints for c in consumptions.values()):
            raise HouseholdError('Complete target-month endpoints required')
        billed = None if period_input.billed is None else period_input.billed.value
        BilledUpdate(identity, billed).validate()
        account = conn.execute('SELECT supplier_account_id FROM household_accounts WHERE household_id=? AND account_id=?', (household, resolved.assignment.account_id)).fetchone()[0]
        if method == 'monthly_amount':
            obligation_basis = 'billed'
        else:
            assert resolved.plan is not None
            obligation_basis = (
                'calculated' if service.preset_key is None or resolved.plan.structure_signature.startswith('utility:')
                else BUILT_IN_PRESETS.get(service.preset_key).obligation_basis
            )
        conn.execute('''INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,provider_id,billing_method,catalog_service_id,assignment_month,preset_key,preset_version,title,payment_account_text,submission_account_text,payment_supplier_account_id,submission_supplier_account_id,calculated,billed,obligation_basis)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (household, month, identity, resolved.assignment.account_id, resolved.assignment.plan_id, resolved.assignment.provider_id, method or 'legacy_quantity', catalog_id, resolved.assignment.effective_month, service.preset_key, service.preset_version, service.title, self._account_text(conn, account), self._account_text(conn, resolved.assignment.submission_supplier_account_id), account, resolved.assignment.submission_supplier_account_id, None if calculation is None else str(calculation.total), None if billed is None else str(billed), obligation_basis))
        components = {c.key: c for c in resolved.plan.components} if resolved.plan else {}
        if calculation is not None:
            for index, line in enumerate(calculation.lines):
                component = components[line.name]
                conn.execute('INSERT INTO household_charge_lines VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (household, month, identity, index, component.key, component.title, component.kind.value, component.unit, None if line.consumption is None else str(line.consumption), str(line.rate), str(line.amount), line.interval_start, line.interval_end))
        for quantity in period_input.quantities:
            if quantity.value is None:
                raise HouseholdError('Missing quantity')
            conn.execute('INSERT INTO household_charge_inputs VALUES (?,?,?,?,?)', (household, month, identity, quantity.key, str(quantity.value)))
        # Versioned self-contained provenance is also the future correction input.
        metadata = {}
        if resolved.measurement_bindings is not None or service.preset_key is None or resolved.effective_catalog_service_id is not None:
            metadata = {'measurement_bindings': [asdict(b) for b in resolved.measurement_bindings or ()],
                        'billing_mode': self.definition(resolved).billing_mode.value,
                        'measurement_roles': [dict(r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (resolved.assignment.plan_id,))]}
            compatibility = conn.execute('SELECT a.offering_id,c.service_type_id,o.provider_id,g.origin FROM utility_agreements g LEFT JOIN utility_assignment_metadata a ON a.service_id=g.service_id AND a.household_id=g.household_id AND a.effective_month=? LEFT JOIN utility_connections c USING(connection_id) LEFT JOIN utility_provider_offerings o ON o.offering_id=a.offering_id WHERE g.household_id=? AND g.service_id=?', (resolved.assignment.effective_month, household, identity)).fetchone()
            if compatibility is not None:
                metadata['configuration'] = dict(compatibility)
        if resolved.effective_catalog_service_id is not None:
            metadata['catalogue_reading_roles'] = [
                asdict(role) for role in _tariff_reading_roles(conn, resolved.assignment.plan_id)
            ]
        if agreement_interval is not None:
            metadata['agreement_interval'] = [day.isoformat() for day in agreement_interval]
        if terminal_date is not None:
            metadata['terminal_date'] = terminal_date.isoformat()
        catalog = conn.execute('SELECT title FROM utility_catalog_services WHERE catalog_service_id=?',
                               (catalog_id,)).fetchone() if catalog_id else None
        payload = json.dumps({**metadata, 'household_id': household, 'month': month, 'service_id': identity,
                              'catalog_service_id': catalog_id, 'catalog_service_title': catalog[0] if catalog else None,
                              'subscription_title': service.title,
                              'billing_method': method, 'provider_id': resolved.assignment.provider_id,
                              'assignment': asdict(resolved.assignment), 'plan': asdict(resolved.plan) if resolved.plan else None,
                              'bindings': [asdict(b) for b in resolved.bindings],
                              'streams': [asdict(snapshots[key]) for key in sorted({b.stream_id for b in resolved.bindings})],
                              'metered_quantities': [asdict(q) for q in metered], 'corrections': []},
                             default=lambda value: value.value if isinstance(value, ChargeKind) else str(value), sort_keys=True, separators=(',', ':'))
        conn.execute('INSERT INTO household_charge_provenance VALUES (?,?,?,?,?)', (household, month, identity, 3, payload))

    @staticmethod
    def _read(conn: sqlite3.Connection, household_id: str, month: str) -> HouseholdPeriodSnapshot:
        validate_month(month)
        period = conn.execute('SELECT revision FROM household_periods WHERE household_id=? AND month=?', (household_id, month)).fetchone()
        if period is None:
            raise HouseholdError('Unknown household month')
        charges = []
        for row in conn.execute('SELECT * FROM household_charges WHERE household_id=? AND month=? ORDER BY service_id', (household_id, month)):
            identity = (household_id, month, row['service_id'])
            lines = tuple(ChargeLineSnapshot(r['component_key'], r['title'], ChargeKind(r['charge_kind']), r['unit'], None if r['quantity'] is None else Decimal(r['quantity']), Decimal(r['rate']), Decimal(r['amount']), r['interval_start'], r['interval_end']) for r in conn.execute('SELECT * FROM household_charge_lines WHERE household_id=? AND month=? AND service_id=? ORDER BY line_index', identity))
            inputs = tuple((r[0], Decimal(r[1])) for r in conn.execute('SELECT component_key,value FROM household_charge_inputs WHERE household_id=? AND month=? AND service_id=? ORDER BY component_key', identity))
            provenance = conn.execute('SELECT payload FROM household_charge_provenance WHERE household_id=? AND month=? AND service_id=?', identity).fetchone()
            if provenance is None:
                raise HouseholdError('Missing saved provenance')
            charges.append(HouseholdChargeSnapshot(household_id, month, row['service_id'], row['account_id'], row['plan_id'], row['title'], row['preset_key'], row['payment_account_text'], row['submission_account_text'], None if row['calculated'] is None else Decimal(row['calculated']), None if row['billed'] is None else Decimal(row['billed']), row['obligation_basis'], row['revision'], lines, inputs, str(provenance[0]), row['catalog_service_id']))
        partial = conn.execute(
            'SELECT 1 FROM household_partial_periods WHERE household_id=? AND month=?',
            (household_id, month),
        ).fetchone() is not None
        return HouseholdPeriodSnapshot(household_id, month, period[0], tuple(charges), partial)

    def read(self, household_id: str, month: str) -> HouseholdPeriodSnapshot:
        with self.households.transaction() as conn:
            return self._read(conn, household_id, month)

    def list_periods(self, household_id: str) -> tuple[str, ...]:
        with self.households.transaction() as conn:
            return tuple(str(r[0]) for r in conn.execute(
                'SELECT month FROM household_periods p WHERE household_id=? AND ('
                'NOT EXISTS (SELECT 1 FROM household_partial_periods q WHERE q.household_id=p.household_id AND q.month=p.month) '
                'OR EXISTS (SELECT 1 FROM household_charges c WHERE c.household_id=p.household_id AND c.month=p.month)) '
                'ORDER BY month DESC', (household_id,),
            ))


class HouseholdPeriodReader:
    """Scoped desktop projections sourced exclusively from saved snapshots."""
    def __init__(self, periods, household_id):
        self.periods = periods
        self.household_id = household_id

    def list_periods(self):
        return self.periods.list_periods(self.household_id)

    @staticmethod
    def _details(charge):
        from application.household_storage import HouseholdBillDetails
        from core.period_workflow import CalculationDetailsStatus, MeterReadingSnapshot

        payload = json.loads(charge.provenance)
        if 'source_kind' in payload:
            from adapters.household_migration_history import imported_details
            return imported_details(charge)
        readings = []
        active = []
        catalogue_roles = payload.get('catalogue_reading_roles')
        if 'measurement_bindings' in payload:
            saved_roles = payload['measurement_roles'] if catalogue_roles is None else catalogue_roles
            roles = tuple(MeterChannelDefinition(r['role_key'], r['title'], r['unit']) for r in saved_roles)
            mode = BillingMode(payload['billing_mode'])
        else:
            preset = BUILT_IN_PRESETS.get(charge.preset_key)
            roles = tuple(MeterChannelDefinition(r.key, r.title, r.unit) for r in sorted(preset.channels, key=lambda r: r.sort_order))
            mode = BillingMode(preset.catalog_mode)
        components = {component['key']: component for component in (payload['plan'] or {}).get('components', ())}
        sources = {}
        for saved in payload['streams']:
            for channel in saved['stream']['channels']:
                sources[(saved['stream']['stream_id'], channel['channel_id'])] = (saved, channel)
        bound = {}
        for binding in payload['bindings']:
            role = components[binding['component_key']]['channel_key']
            source = (binding['stream_id'], binding['channel_id'])
            bound[(role, source)] = sources[source]
        stream_numbers = dict.fromkeys(stream_id for _, (stream_id, _) in bound)
        stream_numbers = {stream_id: index for index, stream_id in enumerate(stream_numbers, 1)}
        for role in roles:
            for (key, source), (saved, channel) in bound.items():
                if key != role.key:
                    continue
                if role.key not in active:
                    active.append(role.key)
                # Only the exact saved bound source and containing episode supply endpoints.
                episode = next((e for e in reversed(saved['episodes']) if e['opening']['month'] <= charge.month and (e['closing'] is None or e['closing']['month'] >= charge.month)), None)
                if episode is None:
                    continue
                endpoints = {r['month']: r['values'] for r in episode['readings']}
                if episode['closing'] is not None:
                    endpoints[episode['closing']['month']] = episode['closing_values']
                current = endpoints.get(charge.month)
                if current is None:
                    continue
                previous = {v['channel_id']: Decimal(v['value']) for v in episode['opening_values']}
                for observed_month in sorted(endpoints):
                    if observed_month >= charge.month:
                        break
                    previous.update((v['channel_id'], Decimal(v['value'])) for v in endpoints[observed_month])
                values = {v['channel_id']: Decimal(v['value']) for v in current}
                channel_id = source[1]
                if channel_id in values:
                    title = role.title
                    unit = channel['unit']
                    if catalogue_roles is not None:
                        unit = role.unit
                        if len(stream_numbers) > 1:
                            title = f'Лічильник №{stream_numbers[source[0]]} · {title}'
                    readings.append(MeterReadingSnapshot(role.key, title, unit, values[channel_id], previous.get(channel_id)))
        assignment = payload['assignment']
        return HouseholdBillDetails(
            period=charge.month, service_key=charge.service_id, title=charge.title,
            account_number=charge.payment_account_text or '',
            billing_mode=mode,
            readings=tuple(readings), lines=charge.lines,
            calculation_details=CalculationDetailsStatus.NOT_APPLICABLE if mode is BillingMode.BILLED_ONLY else CalculationDetailsStatus.SNAPSHOT,
            calculated=charge.calculated, billed=charge.billed,
            active_channel_keys=tuple(active), account_key=charge.account_id,
            reading_account_number=charge.submission_account_text or '',
            reading_account_key=assignment['submission_supplier_account_id'] or '',
            preset_key=charge.preset_key, household_id=charge.household_id,
            plan_id=charge.plan_id, catalogue_reading_captions=catalogue_roles is not None,
        )

    def get_period_details(self, month):
        from application.household_storage import HouseholdPeriodDetails

        if month not in self.list_periods():
            validate_month(month)
            return None
        snapshot = self.periods.read(self.household_id, month)
        household = next(h for h in self.periods.households.list_households() if h.household_id == self.household_id)
        charges = snapshot.charges
        charges = _saved_charge_order(charges)
        utilities = tuple(self._details(c) for c in charges)
        billed = [u.billed for u in utilities if u.billed is not None]
        return HouseholdPeriodDetails(month, utilities,
            sum((u.calculated or Decimal('0') for u in utilities), Decimal('0')),
            sum(billed, Decimal('0')) if billed else None, self.household_id, household.name)

    def get_utility_details(self, month, service_id):
        details = self.get_period_details(month)
        return next((u for u in details.utilities if u.service_key == service_id), None) if details else None

    def list_period_details(self, start_period=None, end_period=None):
        if (start_period is None) != (end_period is None):
            raise HouseholdError('Both bounds required')
        if start_period is not None:
            assert end_period is not None
            validate_month(start_period)
            validate_month(end_period)
            if start_period > end_period:
                raise HouseholdError('Invalid period range')
        return tuple(self.get_period_details(m) for m in self.list_periods() if start_period is None or start_period <= m <= end_period)

    def get_utilities(self, month):
        from core.services import PeriodUtility

        details = self.get_period_details(month)
        if details is None:
            return ()
        from adapters.household_migration_history import imported_projection
        charges = {c.service_id: c for c in self.periods.read(self.household_id, month).charges}
        def project(u):
            charge = charges[u.service_key]
            provenance = json.loads(charge.provenance)
            if provenance.get('source_kind') == 'legacy_import':
                return imported_projection(charge)
            components = (provenance['plan'] or {}).get('components', ())
            explicit = 'measurement_bindings' in provenance
            if explicit:
                roles = provenance.get('catalogue_reading_roles', provenance.get('measurement_roles', ()))
                role_info = {role['role_key']: (role['title'], role['unit'], True) for role in roles}
            else:
                roles = sorted(BUILT_IN_PRESETS.get(charge.preset_key).channels, key=lambda role: role.sort_order)
                role_info = {role.key: (role.title, role.unit, role.show_unit) for role in roles}
            quantities = [c for c in components if c['kind'] == 'quantity']
            saved = dict(charge.inputs)
            values = []
            for reading in u.readings:
                title, unit, show_unit = role_info[reading.channel_key]
                if u.catalogue_reading_captions:
                    label = f'{reading.title} '
                else:
                    label = f'{title} ' if len(roles) > 1 else ''
                suffix = f' {unit}' if show_unit and unit else ''
                values.append(f'{label}{reading.value}{suffix}')
            for component in quantities:
                if component['key'] not in saved:
                    continue
                label = f"{component['title']} " if len(quantities) > 1 or roles else ''
                unit = f" {component['unit']}" if component['unit'] else ''
                values.append(f"{label}{saved[component['key']]}{unit}")
            if values:
                caption = (('Показники:' if len(roles) > 1 else 'Показник:') if roles else 'Обсяг:') if explicit else BUILT_IN_PRESETS.get(charge.preset_key).reading_caption
                description = ' '.join(part for part in (caption, ' | '.join(values)) if part)
            else:
                description = 'Фіксований тариф' if components and all(c['kind'] == 'fixed' for c in components) else ''
            return PeriodUtility(u.service_key, u.title, description, u.account_number, u.account_key, u.calculated, u.billed, u.billing_mode, u.reading_account_number, u.reading_account_key)

        return tuple(project(u) for u in details.utilities)

    def get_reminders(self, now) -> tuple[Reminder, ...]:
        editor = self.periods.reading_editor(self.household_id, None, amend=False)
        if editor.period_revision is not None or editor.unavailable_reason:
            return ()
        blocked = dict(editor.terminal_blockers).keys() | set(editor.installation_blockers)
        outstanding = {stream for stream, _ in editor.pending_readings
                       if stream in editor.eligible_streams and stream not in blocked}
        clauses = []
        for service in editor.services:
            streams = {binding.stream_id for binding in service.bindings}
            if streams & outstanding:
                clauses.append(f'{service.service.title}: потрібні показники за {editor.month}')
            if (service.assignment.billing_method == 'monthly_amount'
                    and service.service.service_id in editor.eligible_services):
                clauses.append(f'{service.service.title}: потрібна сума постачальника за {editor.month}')
        if not clauses:
            return ()
        return (Reminder(ReminderKind.READINGS_MISSING, 'Потрібні показники', '\n'.join(clauses)),)
