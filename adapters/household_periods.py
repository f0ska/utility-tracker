"""Atomic household month snapshots with explicit episode-local quantities."""
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import date, timedelta
from decimal import Decimal

from adapters.household_metering import HouseholdMetering
from adapters.provider_availability import (
    ended_canonical_stream,
    terminal_month_before_write,
)
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.collection import (
    assert_monthly_endpoint_mutable,
    first_installation_binding,
    period_episodes,
    period_services,
    requires_legacy_installation,
    requires_resumption_opening,
)
from adapters.sqlite_households.records import require_household_status
from adapters.sqlite_households.resolution import read_quantity_defaults
from adapters.sqlite_households.saved_state import charge_write_scope
from application.household_storage import (
    HouseholdChargeSnapshot,
    HouseholdPeriodEditor,
    HouseholdPeriodSnapshot,
    HouseholdServiceQuantities,
    HouseholdStreamInput,
)
from core.catalog import ChargeKind, MeterChannelDefinition, UtilityDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdError,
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
from core.period_workflow import (
    BilledUpdate,
    ChargeLineSnapshot,
    NamedValue,
    UtilityPeriodInput,
    calculate_utility_period,
    validate_monthly_amount,
)
from core.reminders import Reminder, ReminderKind
from core.service_presets import BUILT_IN_PRESETS
from core.services import BillingMode


class HouseholdPeriods:
    def __init__(self, households: SQLiteHouseholds):
        self.households = households
        self.metering = HouseholdMetering(households)

    @staticmethod
    def _resolved(conn: sqlite3.Connection, household_id: str, month: str) -> tuple[ResolvedService, ...]:
        if not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (household_id,)).fetchone():
            raise HouseholdError('Unknown household')
        return period_services(conn, household_id, month)

    def _editor(self, conn: sqlite3.Connection, household_id: str, month: str) -> HouseholdPeriodEditor:
        validate_month(month)
        from db_household_migration import assert_cutover, is_imported_placeholder
        assert_cutover(conn, household_id, month)
        services = self._resolved(conn, household_id, month)
        streams = tuple(
            self._replacement_snapshot(conn, self.metering.owned(conn, household_id, stream), month)
            for stream in sorted({b.stream_id for s in services for b in s.bindings})
        )
        row = conn.execute('SELECT revision FROM household_periods WHERE household_id=? AND month=?', (household_id, month)).fetchone()
        unsaved = row is None or is_imported_placeholder(conn, household_id, month)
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
        return HouseholdPeriodEditor(
            household_id, month, services, streams, None if unsaved or row is None else row[0], tuple(quantities), blockers,
        )

    def editor(self, household_id: str, month: str) -> HouseholdPeriodEditor:
        with self.households.transaction() as conn:
            return self._editor(conn, household_id, month)

    @staticmethod
    def definition(resolved: ResolvedService) -> UtilityDefinition:
        service = resolved.service
        if resolved.assignment.billing_method == 'monthly_amount':
            return UtilityDefinition(service.service_id, service.title, BillingMode.BILLED_ONLY, account_key=resolved.assignment.account_id, household_id=service.household_id)
        if resolved.plan is None:
            raise HouseholdError('Service configuration requires a tariff plan')
        if service.preset_key is None or resolved.plan.structure_signature.startswith('utility:'):
            return UtilityDefinition(service.service_id, service.title, BillingMode.METERED, account_key=resolved.assignment.account_id, components=resolved.plan.components, household_id=service.household_id)
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        return UtilityDefinition(service.service_id, service.title, BillingMode(preset.catalog_mode), account_key=resolved.assignment.account_id,
                                 channels=tuple(MeterChannelDefinition(c.key, c.title, c.unit, c.show_unit) for c in preset.channels),
                                 components=resolved.plan.components, preset_key=preset.key, preset_version=preset.version, household_id=service.household_id)

    def definitions(self, household_id: str, month: str) -> tuple[UtilityDefinition, ...]:
        return tuple(self.definition(s) for s in self.editor(household_id, month).services)

    @staticmethod
    def _account_text(conn: sqlite3.Connection, supplier_account: str | None) -> str | None:
        if supplier_account is None:
            return None
        row = conn.execute('SELECT account_number FROM metering_supplier_accounts WHERE supplier_account_id=?', (supplier_account,)).fetchone()
        return None if row is None else str(row[0])

    @staticmethod
    def _replacement_snapshot(conn, snapshot, month):
        """Use the physical final for billing while preserving the earlier collection closure."""
        row = conn.execute(
            'SELECT i.physical_final FROM household_meter_installations i JOIN metering_episodes e USING(episode_id) '
            "WHERE e.stream_id=? AND i.removed_month=? AND json_extract(i.physical_final,'$[1]')='replacement-final'",
            (snapshot.stream.stream_id, month),
        ).fetchone()
        if row is None:
            return snapshot
        episode = snapshot.episodes[-1]
        assert episode.closing is not None and episode.closing_values is not None
        _, _, raw_values = json.loads(row[0])
        final = replace(
            episode, closing=MeterBoundary(month, 0),
            closing_values=tuple(ChannelValue(channel, Decimal(value)) for channel, value in raw_values),
            readings=(*episode.readings, MonthlyReading(episode.closing.month, episode.closing_values)),
        )
        return replace(snapshot, episodes=(*snapshot.episodes[:-1], final))

    def save(self, expected: HouseholdPeriodEditor, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot:
        with self.households.transaction(write=True) as conn:
            require_household_status(conn, expected.household_id, archived=False)
            fresh = self._editor(conn, expected.household_id, expected.month)
            if fresh != expected:
                raise HouseholdConflictError('Month configuration or readings changed')
            if expected.period_revision is not None:
                raise HouseholdError('Month is already saved; snapshots are immutable')
            household, month = expected.household_id, expected.month
            if len({i.service_key for i in inputs}) != len(inputs) or {i.service_key for i in inputs} != {s.service.service_id for s in fresh.services}:
                raise HouseholdError('Inputs must cover exactly the active service instances')
            if len({(r.stream_id, r.month or month) for r in readings}) != len(readings):
                raise HouseholdError('Duplicate stream endpoint')
            streams = {
                s.stream.stream_id: self.metering.owned(conn, household, s.stream.stream_id)
                for s in fresh.streams
            }
            for snapshot in streams.values():
                self.metering.record_installations(conn, snapshot)
            if {r.stream_id for r in readings} - streams.keys():
                raise HouseholdError('Inactive or foreign stream endpoint')
            participating = {
                stream_id: episodes[0] for stream_id, snapshot in streams.items()
                if (episodes := period_episodes(snapshot, month))
            }
            previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7] if month != '0001-01' else None
            for endpoint in readings:
                snapshot = streams[endpoint.stream_id]
                if endpoint.stream_id not in participating:
                    raise HouseholdError('Inactive stream endpoint')
                reading_month = endpoint.month or month
                if reading_month not in (previous, month):
                    raise HouseholdError('Only current and immediately preceding endpoints are accepted')
                terminal = terminal_month_before_write(conn, snapshot, reading_month, endpoint.episode_id)
                if terminal is not None:
                    raise HouseholdError(f'Complete final readings for {terminal} before continuing collection')
                if (ended_canonical_stream(conn, endpoint.stream_id, reading_month)
                        and not self.metering.collecting(conn, household, endpoint.stream_id, reading_month)):
                    raise HouseholdError('Inactive stream endpoint')
                if {v.channel_id for v in endpoint.values} != {c.channel_id for c in snapshot.stream.channels}:
                    raise HouseholdError('Complete endpoint required')
                assert_monthly_endpoint_mutable(conn, snapshot, endpoint.episode_id, reading_month, endpoint.values)
                self.metering.meters._save_monthly_reading(conn, endpoint.stream_id, endpoint.episode_id, MonthlyReading(reading_month, endpoint.values), self.metering.owned(conn, household, endpoint.stream_id).revision)
            snapshots = {key: self.metering.owned(conn, household, key) for key in streams}
            consumptions = {}
            billing_snapshots = {}
            for stream_id, snapshot in snapshots.items():
                billing_snapshot = self._replacement_snapshot(conn, snapshot, month)
                opened = participating.get(stream_id)
                if opened is None and billing_snapshot == snapshot:
                    if requires_legacy_installation(stream_id, fresh.services):
                        raise HouseholdError('Stream requires a confirmed installation or resumption opening')
                    if requires_resumption_opening(conn, snapshot, month, fresh.services):
                        raise HouseholdError('Stream requires a confirmed resumption opening')
                elif opened is not None:
                    terminal = terminal_month_before_write(conn, snapshot, month, opened.episode_id)
                    if terminal is not None:
                        raise HouseholdError(f'Complete final readings for {terminal} before continuing collection')
                    if (previous is not None and opened.opening.month < month
                            and not self.metering.collecting(conn, household, stream_id, previous)
                            and not first_installation_binding(conn, snapshot, month)):
                        raise HouseholdError('Inactive gap requires a fresh opening episode')
                billing_snapshots[stream_id] = billing_snapshot
                consumptions[stream_id] = calculate_monthly_consumption(snapshot.stream, billing_snapshot.episodes, month)
            from db_household_migration import is_imported_placeholder
            if is_imported_placeholder(conn, household, month):
                conn.execute('UPDATE household_periods SET revision=1 WHERE household_id=? AND month=? AND revision=0', (household, month))
            else:
                conn.execute('INSERT INTO household_periods(household_id,month) VALUES (?,?)', (household, month))
            identities = tuple((household, month, s.service.service_id) for s in fresh.services)
            if identities:
                with charge_write_scope(conn, 'period_save', identities):
                    by_service = {i.service_key: i for i in inputs}
                    for service in fresh.services:
                        self._save_charge(conn, service, month, by_service[service.service.service_id], billing_snapshots, consumptions)
            # Endpoint closure is transactionally part of the final active save.
            for stream_id in participating:
                if not self.metering.collecting(conn, household, stream_id, next_month(month)):
                    episodes = snapshots[stream_id].episodes
                    if (episodes and episodes[-1].opening.month > month
                            and any(e.closing is not None and e.closing.month == month for e in episodes)):
                        continue
                    self.metering.close_dormant(conn, household, stream_id, month)
                else:
                    conn.execute('INSERT INTO household_stream_collection(stream_id,household_id,last_active_month) VALUES (?,?,?) ON CONFLICT(stream_id) DO UPDATE SET last_active_month=max(last_active_month,excluded.last_active_month),dormant_after_month=NULL,revision=revision+1', (stream_id, household, month))
            result = self._read(conn, household, month)
        return result

    def _save_charge(self, conn, resolved, month, period_input, snapshots, consumptions):
        service = resolved.service
        household, identity = service.household_id, service.service_id
        method = resolved.assignment.billing_method
        if method == 'legacy_quantity' or (resolved.plan and any(c.kind == ChargeKind.QUANTITY for c in resolved.plan.components)):
            raise HouseholdError('Service configuration requires replacement of the quantity plan')
        if method == 'monthly_amount':
            validate_monthly_amount(period_input)
        if period_input.readings:
            raise HouseholdError('Use explicit stream endpoints')
        if len({q.key for q in period_input.quantities}) != len(period_input.quantities):
            raise HouseholdError('Duplicate quantity')
        metered = []
        complete = True
        quantities = {}
        for binding in resolved.bindings:
            consumption = consumptions[binding.stream_id]
            channel = next(c for c in consumption.channels if c.channel_id == binding.channel_id)
            installed = bool(period_episodes(snapshots[binding.stream_id], month))
            quantities[binding.stream_id, binding.channel_id] = channel.quantity if installed else None
        if resolved.measurement_bindings is not None:
            metered = [NamedValue(b.component_key, aggregate_measurement(b, quantities)) for b in resolved.measurement_bindings]
        else:
            metered = [NamedValue(b.component_key, quantities[b.stream_id, b.channel_id]) for b in resolved.bindings]
        expected_metered = {component.key for component in resolved.plan.components
                            if component.kind == ChargeKind.METERED} if resolved.plan else set()
        complete = expected_metered == {q.key for q in metered} and all(q.value is not None for q in metered)
        calculation = calculate_utility_period(month, self.definition(resolved), period_input, metered_quantities=tuple(metered)) if complete else None
        if not complete and any(c.missing_endpoints for c in consumptions.values()):
            raise HouseholdError('Complete immediately preceding and current endpoints required')
        billed = None if period_input.billed is None else period_input.billed.value
        BilledUpdate(identity, billed).validate()
        account = conn.execute('SELECT supplier_account_id FROM household_accounts WHERE household_id=? AND account_id=?', (household, resolved.assignment.account_id)).fetchone()[0]
        obligation_basis = 'billed' if method == 'monthly_amount' else ('calculated' if service.preset_key is None or resolved.plan.structure_signature.startswith('utility:') else BUILT_IN_PRESETS.get(service.preset_key).obligation_basis)
        conn.execute('''INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,provider_id,billing_method,catalog_service_id,assignment_month,preset_key,preset_version,title,payment_account_text,submission_account_text,payment_supplier_account_id,submission_supplier_account_id,calculated,billed,obligation_basis)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (household, month, identity, resolved.assignment.account_id, resolved.assignment.plan_id, resolved.assignment.provider_id, method or 'legacy_quantity', service.catalog_service_id, resolved.assignment.effective_month, service.preset_key, service.preset_version, service.title, self._account_text(conn, account), self._account_text(conn, resolved.assignment.submission_supplier_account_id), account, resolved.assignment.submission_supplier_account_id, None if calculation is None else str(calculation.total), None if billed is None else str(billed), obligation_basis))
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
        if resolved.measurement_bindings is not None or service.preset_key is None:
            metadata = {'measurement_bindings': [asdict(b) for b in resolved.measurement_bindings or ()],
                        'billing_mode': self.definition(resolved).billing_mode.value,
                        'measurement_roles': [dict(r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (resolved.assignment.plan_id,))]}
            compatibility = conn.execute('SELECT a.offering_id,c.service_type_id,o.provider_id,g.origin FROM utility_agreements g LEFT JOIN utility_assignment_metadata a ON a.service_id=g.service_id AND a.household_id=g.household_id AND a.effective_month=? LEFT JOIN utility_connections c USING(connection_id) LEFT JOIN utility_provider_offerings o ON o.offering_id=a.offering_id WHERE g.household_id=? AND g.service_id=?', (resolved.assignment.effective_month, household, identity)).fetchone()
            if compatibility is not None:
                metadata['configuration'] = dict(compatibility)
        catalog = conn.execute('SELECT title FROM utility_catalog_services WHERE catalog_service_id=?', (service.catalog_service_id,)).fetchone() if service.catalog_service_id else None
        payload = json.dumps({**metadata, 'household_id': household, 'month': month, 'service_id': identity,
                              'catalog_service_id': service.catalog_service_id, 'catalog_service_title': catalog[0] if catalog else None,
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
        return HouseholdPeriodSnapshot(household_id, month, period[0], tuple(charges))

    def read(self, household_id: str, month: str) -> HouseholdPeriodSnapshot:
        with self.households.transaction() as conn:
            return self._read(conn, household_id, month)

    def list_periods(self, household_id: str) -> tuple[str, ...]:
        with self.households.transaction() as conn:
            return tuple(str(r[0]) for r in conn.execute('SELECT month FROM household_periods WHERE household_id=? ORDER BY month DESC', (household_id,)))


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
        if 'measurement_bindings' in payload:
            roles = tuple(MeterChannelDefinition(r['role_key'], r['title'], r['unit']) for r in payload['measurement_roles'])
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
                previous_month = (date.fromisoformat(charge.month + '-01') - timedelta(days=1)).strftime('%Y-%m')
                previous = endpoints.get(previous_month)
                if previous is None and episode['opening']['month'] == charge.month:
                    previous = episode['opening_values']
                previous = {v['channel_id']: Decimal(v['value']) for v in previous or ()}
                values = {v['channel_id']: Decimal(v['value']) for v in current}
                channel_id = source[1]
                if channel_id in values:
                    readings.append(MeterReadingSnapshot(role.key, role.title, channel['unit'], values[channel_id], previous.get(channel_id)))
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
            plan_id=charge.plan_id,
        )

    def get_period_details(self, month):
        from application.household_storage import HouseholdPeriodDetails

        if month not in self.list_periods():
            validate_month(month)
            return None
        snapshot = self.periods.read(self.household_id, month)
        household = next(h for h in self.periods.households.list_households() if h.household_id == self.household_id)
        charges = snapshot.charges
        if charges and all(json.loads(c.provenance).get('source_kind') == 'legacy_import' for c in charges):
            charges = tuple(sorted(charges, key=lambda c: json.loads(c.provenance)['raw_source'].get('source_order', 0)))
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
                roles = provenance.get('measurement_roles', ())
                role_info = {role['role_key']: (role['title'], role['unit'], True) for role in roles}
            else:
                roles = sorted(BUILT_IN_PRESETS.get(charge.preset_key).channels, key=lambda role: role.sort_order)
                role_info = {role.key: (role.title, role.unit, role.show_unit) for role in roles}
            quantities = [c for c in components if c['kind'] == 'quantity']
            saved = dict(charge.inputs)
            values = []
            for reading in u.readings:
                title, unit, show_unit = role_info[reading.channel_key]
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
        month = (now.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')
        from db_household_migration import household_cutover_month
        with self.periods.households.transaction() as conn:
            cutover = household_cutover_month(conn, self.household_id)
            if cutover is not None and month < cutover:
                return ()
            editor = self.periods._editor(conn, self.household_id, month)
        reminders = []
        if month not in self.list_periods():
            missing_by_stream = {}
            blocked_streams = dict(editor.terminal_blockers)
            for snapshot in editor.streams:
                if snapshot.stream.stream_id in blocked_streams:
                    continue
                consumption = calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)
                missing_by_stream[snapshot.stream.stream_id] = {
                    endpoint.month for endpoint in consumption.missing_endpoints
                }
            clauses = []
            for resolved in editor.services:
                months = set()
                for stream_id in {binding.stream_id for binding in resolved.bindings}:
                    months.update(missing_by_stream.get(stream_id, ()))
                if months:
                    clauses.append(f"{resolved.service.title}: потрібні показники за {', '.join(sorted(months))}")
            if clauses:
                reminders.append(Reminder(ReminderKind.READINGS_MISSING, 'Потрібні показники', '\n'.join(clauses)))
        return tuple(reminders)
