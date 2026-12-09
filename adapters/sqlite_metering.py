"""Transactional metering storage, explicitly activated by its caller."""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import db
import db_utility_configuration as configuration
from adapters.provider_availability import (
    ended_canonical_stream,
    terminal_month_before_write,
)
from adapters.sqlite_catalog_reader import load_utility_definition
from application.metering_storage import MeterOperationResult, PreparedMeterOperation
from core.catalog import ChargeKind, MeterChannelDefinition
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
    MeteringError,
    MonthlyConsumption,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import (
    ComponentBinding,
    Household,
    MeteredServiceCalculation,
    MeteringComponentChoice,
    MeteringConflictError,
    MeteringServiceChoice,
    MeteringStorageError,
    MeteringUnknownIdentityError,
    PreparationFacts,
    PreparationMapping,
    ServiceBinding,
    StreamSnapshot,
    Supplier,
    SupplierAccount,
)
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
)
from db_metering import enabled, initialize


class IncompleteMeterQuantitiesError(PeriodCalculationError):
    """Bound measurement endpoints are missing; no subtotal was priced."""

    def __init__(self, consumptions: tuple[MonthlyConsumption, ...]):
        super().__init__('Incomplete bound meter quantities')
        self._consumptions = consumptions

    @property
    def consumptions(self) -> tuple[MonthlyConsumption, ...]:
        return self._consumptions


def _text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise MeteringStorageError('Identities, names, roles and units must be nonempty strings')


def _revision(value: int) -> None:
    if type(value) is not int or value < 0:
        raise MeteringStorageError('Revision must be a nonnegative integer')


class SQLiteMetering:
    def __init__(self, connection_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = db.get_connection):
        self.connection_factory = connection_factory

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self.connection_factory() as conn:
            try:
                conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield conn
                conn.commit()
            except sqlite3.IntegrityError as error:
                conn.rollback()
                raise MeteringStorageError(str(error)) from error
            except Exception:
                conn.rollback()
                raise

    def initialize(self) -> None:
        with self.connection_factory() as conn:
            initialize(conn)

    def create_household(self, record: Household) -> None:
        _text(record.household_id)
        _text(record.name)
        if record.address is not None and not isinstance(record.address, str):
            raise MeteringStorageError('Address must be text or None')
        with self._transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_households VALUES (?, ?, ?)', (record.household_id, record.name, record.address))

    def create_supplier(self, record: Supplier) -> None:
        _text(record.supplier_id)
        _text(record.name)
        with self._transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_suppliers VALUES (?, ?)', (record.supplier_id, record.name))

    @staticmethod
    def archived_households(conn: sqlite3.Connection) -> frozenset[str]:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_archive_status'",
        ).fetchone():
            return frozenset()
        return frozenset(row[0] for row in conn.execute('SELECT household_id FROM household_archive_status'))

    @classmethod
    def _require_active_owner(cls, conn: sqlite3.Connection, household_id: str) -> None:
        if household_id in cls.archived_households(conn):
            raise MeteringStorageError('Оселя архівована')

    def create_supplier_account(self, record: SupplierAccount) -> None:
        for value in (record.supplier_account_id, record.household_id, record.supplier_id):
            _text(value)
        if not isinstance(record.account_number, str):
            raise MeteringStorageError('Account number must be text')
        with self._transaction(write=True) as conn:
            self._require_active_owner(conn, record.household_id)
            conn.execute('INSERT INTO metering_supplier_accounts VALUES (?, ?, ?, ?)', (record.supplier_account_id, record.household_id, record.supplier_id, record.account_number))

    @staticmethod
    def _identity_row(conn: sqlite3.Connection, table: str, column: str, identity: str) -> sqlite3.Row:
        _text(identity)
        row = conn.execute(f'SELECT * FROM metering_{table} WHERE {column} = ?', (identity,)).fetchone()
        if row is None:
            raise MeteringUnknownIdentityError(f'Unknown {column}: {identity}')
        return row

    def get_household(self, household_id: str) -> Household:
        with self._transaction() as conn:
            row = self._identity_row(conn, 'households', 'household_id', household_id)
            return Household(row['household_id'], row['name'], row['address'])

    def get_supplier(self, supplier_id: str) -> Supplier:
        with self._transaction() as conn:
            row = self._identity_row(conn, 'suppliers', 'supplier_id', supplier_id)
            return Supplier(row['supplier_id'], row['name'])

    def get_supplier_account(self, supplier_account_id: str) -> SupplierAccount:
        with self._transaction() as conn:
            row = self._identity_row(conn, 'supplier_accounts', 'supplier_account_id', supplier_account_id)
            return SupplierAccount(row['supplier_account_id'], row['household_id'], row['supplier_id'], row['account_number'])

    def list_households(self) -> tuple[Household, ...]:
        with self._transaction() as conn:
            archived = self.archived_households(conn)
            return tuple(Household(row['household_id'], row['name'], row['address']) for row in conn.execute(
                'SELECT * FROM metering_households ORDER BY rowid') if row['household_id'] not in archived)

    def list_suppliers(self) -> tuple[Supplier, ...]:
        with self._transaction() as conn:
            return tuple(Supplier(row['supplier_id'], row['name']) for row in conn.execute(
                'SELECT * FROM metering_suppliers ORDER BY rowid'))

    def list_supplier_accounts(self, household_id: str) -> tuple[SupplierAccount, ...]:
        with self._transaction() as conn:
            self._identity_row(conn, 'households', 'household_id', household_id)
            return tuple(SupplierAccount(row['supplier_account_id'], row['household_id'], row['supplier_id'], row['account_number']) for row in conn.execute(
                'SELECT * FROM metering_supplier_accounts WHERE household_id = ? ORDER BY rowid', (household_id,)))

    def list_streams(self, household_id: str) -> tuple[StreamSnapshot, ...]:
        """Append-only creation order supplies stable per-household display ordinals."""
        with self._transaction() as conn:
            self._identity_row(conn, 'households', 'household_id', household_id)
            return tuple(self._load(conn, row['stream_id']) for row in conn.execute(
                'SELECT stream_id FROM metering_streams WHERE household_id = ? ORDER BY rowid', (household_id,)))

    def list_activations(self, household_id: str) -> tuple[tuple[str, str, str], ...]:
        """Immutable activation summaries for the selected household."""
        with self._transaction() as conn:
            self._identity_row(conn, 'households', 'household_id', household_id)
            return tuple((row['stream_id'], row['first_month'], row['baseline_source']) for row in conn.execute(
                'SELECT a.* FROM metering_activations a JOIN metering_streams s USING(stream_id) WHERE s.household_id = ? ORDER BY s.rowid', (household_id,)))

    def list_catalog_choices(self) -> tuple[MeteringServiceChoice, ...]:
        """Active metered components and channel templates, with storage IDs resolved here."""
        with self._transaction() as conn:
            choices: list[MeteringServiceChoice] = []
            for service in conn.execute('SELECT key, title FROM utility_services WHERE active = 1 ORDER BY sort_order, key'):
                channels = tuple(MeterChannelDefinition(row['key'], row['title'], row['unit'], bool(row['show_unit'])) for row in conn.execute(
                    'SELECT * FROM meter_channels WHERE service_key = ? AND active = 1 ORDER BY sort_order, id', (service['key'],)))
                components: list[MeteringComponentChoice] = []
                for row in conn.execute('''SELECT t.id, t.key, t.title, c.key AS channel_key,
                    c.unit, c.service_key AS channel_service, c.active AS channel_active
                    FROM tariff_components t LEFT JOIN meter_channels c ON c.id = t.channel_id
                    WHERE t.service_key = ? AND t.active = 1 AND t.charge_kind = 'metered'
                    ORDER BY t.sort_order, t.id''', (service['key'],)):
                    if row['channel_service'] != service['key'] or not row['channel_active']:
                        raise MeteringStorageError('Invalid active catalog measurement channel')
                    _text(row['unit'])
                    components.append(MeteringComponentChoice(row['id'], row['key'], row['title'], row['channel_key'], row['unit']))
                if channels or components:
                    choices.append(MeteringServiceChoice(service['key'], service['title'], channels, tuple(components)))
            return tuple(choices)

    @staticmethod
    def _binding(conn: sqlite3.Connection, household_id: str, service_key: str) -> ServiceBinding | None:
        row = conn.execute('SELECT * FROM metering_service_bindings WHERE household_id = ? AND service_key = ?', (household_id, service_key)).fetchone()
        if row is None:
            return None
        components = tuple(ComponentBinding(item['component_id'], item['stream_id'], item['channel_id']) for item in conn.execute('SELECT * FROM metering_component_bindings WHERE household_id = ? AND service_key = ? ORDER BY component_id', (household_id, service_key)))
        return ServiceBinding(household_id, service_key, row['payment_supplier_account_id'], row['submission_supplier_account_id'], components)

    def get_service_binding(self, household_id: str, service_key: str) -> ServiceBinding | None:
        _text(household_id)
        _text(service_key)
        with self._transaction() as conn:
            return self._binding(conn, household_id, service_key)

    def save_service_binding(self, record: ServiceBinding, *, expected: ServiceBinding | None) -> None:
        _text(record.household_id)
        _text(record.service_key)
        if not isinstance(record.components, tuple):
            raise MeteringStorageError('Components must be an immutable tuple')
        if len({item.component_id for item in record.components}) != len(record.components):
            raise MeteringStorageError('Duplicate component binding')
        with self._transaction(write=True) as conn:
            self._require_active_owner(conn, record.household_id)
            actual = self._binding(conn, record.household_id, record.service_key)
            if actual != expected:
                raise MeteringConflictError('Service binding changed')
            for account in (record.payment_supplier_account_id, record.submission_supplier_account_id):
                if account is not None:
                    row = self._identity_row(conn, 'supplier_accounts', 'supplier_account_id', account)
                    if row['household_id'] != record.household_id:
                        raise MeteringStorageError('Account belongs to another household')
            if conn.execute('SELECT 1 FROM metering_active_services WHERE service_key = ?', (record.service_key,)).fetchone():
                if actual is None or record.components != actual.components:
                    raise MeteringStorageError('Activated measurement binding is pinned')
                conn.execute('UPDATE metering_service_bindings SET payment_supplier_account_id = ?, submission_supplier_account_id = ? WHERE household_id = ? AND service_key = ?',
                             (record.payment_supplier_account_id, record.submission_supplier_account_id, record.household_id, record.service_key))
                return
            for item in record.components:
                if type(item.component_id) is not int:
                    raise MeteringStorageError('Component identity must be an integer')
                _text(item.stream_id)
                _text(item.channel_id)
                row = conn.execute('''SELECT t.service_key, t.charge_kind, legacy.unit AS measurement_unit, legacy.service_key AS measurement_service,
                    c.unit AS channel_unit, s.household_id FROM tariff_components t
                    LEFT JOIN meter_channels legacy ON legacy.id = t.channel_id
                    JOIN metering_channels c ON c.stream_id = ? AND c.channel_id = ?
                    JOIN metering_streams s ON s.stream_id = c.stream_id WHERE t.id = ?''', (item.stream_id, item.channel_id, item.component_id)).fetchone()
                if row is None or row['service_key'] != record.service_key or row['charge_kind'] != 'metered' or row['measurement_service'] != record.service_key or not isinstance(row['measurement_unit'], str) or not row['measurement_unit'].strip() or row['measurement_unit'] != row['channel_unit'] or row['household_id'] != record.household_id:
                    raise MeteringStorageError('Incompatible component, stream, channel, service or unit')
            conn.execute('''INSERT INTO metering_service_bindings VALUES (?, ?, ?, ?)
                ON CONFLICT(household_id, service_key) DO UPDATE SET
                payment_supplier_account_id = excluded.payment_supplier_account_id,
                submission_supplier_account_id = excluded.submission_supplier_account_id''', (record.household_id, record.service_key, record.payment_supplier_account_id, record.submission_supplier_account_id))
            conn.execute('DELETE FROM metering_component_bindings WHERE household_id = ? AND service_key = ?', (record.household_id, record.service_key))
            conn.executemany('INSERT INTO metering_component_bindings VALUES (?, ?, ?, ?, ?)', [(record.household_id, record.service_key, item.component_id, item.stream_id, item.channel_id) for item in record.components])

    def calculate_service_period(
        self, household_id: str, month: str, period_input: UtilityPeriodInput,
    ) -> MeteredServiceCalculation:
        """Price explicitly bound stored quantities in one read transaction."""
        if period_input.readings:
            raise PeriodCalculationError('Stored quantities and readings are ambiguous sources')
        with self._transaction() as conn:
            return self._calculate_service_period(conn, household_id, month, period_input)

    def _calculate_service_period(self, conn: sqlite3.Connection, household_id: str, month: str, period_input: UtilityPeriodInput) -> MeteredServiceCalculation:
        self._identity_row(conn, 'households', 'household_id', household_id)
        definition = load_utility_definition(conn, period_input.service_key)
        if definition is None:
            raise MeteringUnknownIdentityError('Unknown service')
        binding = self._binding(conn, household_id, definition.key)
        if binding is None:
            raise MeteringUnknownIdentityError('Missing service binding')
        for account in (binding.payment_supplier_account_id, binding.submission_supplier_account_id):
            if account is not None:
                row = self._identity_row(conn, 'supplier_accounts', 'supplier_account_id', account)
                if row['household_id'] != household_id:
                    raise MeteringStorageError('Account belongs to another household')
        rows = {row['id']: row for row in conn.execute(
            'SELECT * FROM tariff_components WHERE service_key = ? AND active = 1 AND charge_kind = ?',
            (definition.key, ChargeKind.METERED.value),
        )}
        ids = [item.component_id for item in binding.components]
        if len(set(ids)) != len(ids) or set(ids) != rows.keys():
            raise MeteringStorageError('Bindings must cover exactly the active metered components')
        streams = tuple(self._load(conn, identity) for identity in sorted({item.stream_id for item in binding.components}))
        snapshots = {snapshot.stream.stream_id: snapshot for snapshot in streams}
        sources: dict[int, tuple[str, str]] = {}
        by_key: dict[str, ComponentBinding] = {}
        for item in binding.components:
            row = rows[item.component_id]
            legacy = conn.execute('SELECT * FROM meter_channels WHERE id = ?', (row['channel_id'],)).fetchone()
            snapshot = snapshots[item.stream_id]
            channel = next((channel for channel in snapshot.stream.channels if channel.channel_id == item.channel_id), None)
            if (legacy is None or not legacy['active'] or legacy['service_key'] != definition.key
                    or snapshot.stream.household_id != household_id or channel is None
                    or not legacy['unit'] or legacy['unit'] != channel.unit):
                raise MeteringStorageError('Incompatible component, stream, channel, service or unit')
            source = (item.stream_id, item.channel_id)
            if legacy['id'] in sources and sources[legacy['id']] != source:
                raise MeteringStorageError('Conflicting sources for one legacy channel')
            sources[legacy['id']] = source
            by_key[row['key']] = item
        consumptions = tuple(calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month) for snapshot in streams)
        quantities = {(result.stream_id, channel.channel_id): channel.quantity for result in consumptions for channel in result.channels}
        resolved: list[NamedValue] = []
        for component in definition.components:
            if component.kind is ChargeKind.METERED:
                item = by_key[component.key]
                quantity = quantities[(item.stream_id, item.channel_id)]
                if quantity is None:
                    raise IncompleteMeterQuantitiesError(consumptions)
                resolved.append(NamedValue(component.key, quantity))
        metered_quantities = tuple(resolved)
        calculation = calculate_utility_period(month, definition, period_input, metered_quantities=metered_quantities)
        return MeteredServiceCalculation(household_id, month, definition, period_input, binding, streams, consumptions, metered_quantities, calculation)

    def commit_preparation(
        self, household_id: str, stream_id: str, clock: Callable[[], date],
        decide: Callable[[PreparationFacts], PreparedMeterOperation],
    ) -> MeterOperationResult:
        """Run data-only policy once with fresh facts under the write lock."""
        with self._transaction(write=True) as conn:
            try:
                self._require_active_owner(conn, household_id)
                facts = self._preparation_facts(conn, household_id, stream_id, clock)
            except (MeteringStorageError, MeteringError) as error:
                raise MeteringConflictError('Стан змінився; відкрийте форму знову') from error
            operation = decide(facts)
            if not isinstance(operation, PreparedMeterOperation):
                raise MeteringStorageError('Invalid prepared operation')
            adoption = operation.action == 'adoption'
            installing = operation.action == 'install' or (adoption and operation.meter_present is True)
            if (operation.action not in ('adoption', 'install', 'remove')
                    or (type(operation.meter_present) is not bool if adoption else operation.meter_present is not None)
                    or (operation.baseline_source not in ('absent', 'manual', 'confirmed_legacy', 'mixed_confirmed_legacy') if adoption else operation.baseline_source is not None)
                    or (adoption and ((operation.meter_present is False) != (operation.baseline_source == 'absent')))
                    or (not isinstance(operation.values, tuple))
                    or (adoption and not operation.meter_present and operation.values)
                    or (not installing and operation.new_episode_id is not None)):
                raise MeteringStorageError('Invalid prepared operation')
            try:
                if not isinstance(operation.operation_month, str) or len(operation.operation_month) != 7:
                    raise ValueError
                date.fromisoformat(operation.operation_month + '-01')
            except ValueError as error:
                raise MeteringStorageError('Invalid prepared operation') from error
            if installing:
                if operation.new_episode_id is None:
                    raise MeteringStorageError('Invalid prepared operation')
                _text(operation.new_episode_id)
            snapshot = facts.snapshot
            if operation.action == 'remove':
                self._require_terminal_endpoint(conn, snapshot, operation.operation_month)
            self._require_household_cutoff_authority(conn, stream_id, operation.operation_month)
            if adoption:
                assert operation.baseline_source is not None
                self._activate(conn, facts, operation.operation_month, operation.baseline_source)
                if not operation.meter_present:
                    snapshot = replace(snapshot, revision=snapshot.revision + 1)
                    self._advance(conn, snapshot)
            if installing:
                assert operation.new_episode_id is not None
                snapshot = self._install(conn, stream_id, operation.new_episode_id, operation.operation_month, operation.values, snapshot.revision)
            elif operation.action == 'remove':
                episode = next((e for e in snapshot.episodes if e.closing is None), None)
                if episode is None:
                    raise MeteringStorageError('No active meter episode')
                snapshot = self._remove(conn, stream_id, episode.episode_id, operation.operation_month, operation.values, snapshot.revision)
            result = MeterOperationResult(snapshot, self._activation_facts(conn, stream_id))
        return result

    def load_preparation_facts(
        self, household_id: str, stream_id: str, clock: Callable[[], date],
    ) -> PreparationFacts:
        """Load all preparation inputs from one snapshot; never initialize or write."""
        with self._transaction() as conn:
            return self._preparation_facts(conn, household_id, stream_id, clock)

    def _preparation_facts(
        self, conn: sqlite3.Connection, household_id: str, stream_id: str,
        clock: Callable[[], date],
    ) -> PreparationFacts:
        now = clock()
        current = now.strftime('%Y-%m')
        previous_date = now.replace(day=1) - timedelta(days=1)
        previous = previous_date.strftime('%Y-%m')
        baseline_month = (previous_date.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')
        self._identity_row(conn, 'households', 'household_id', household_id)
        self._reject_migrated(conn, stream_id)
        snapshot = self._load(conn, stream_id)
        if snapshot.stream.household_id != household_id:
            raise MeteringStorageError('Stream belongs to another household')
        services = [row[0] for row in conn.execute(
            'SELECT DISTINCT service_key FROM metering_component_bindings WHERE household_id = ? AND stream_id = ? ORDER BY service_key',
            (household_id, stream_id))]
        if not services:
            raise MeteringStorageError('Missing complete service binding scope')
        bindings: list[ServiceBinding] = []
        catalog: list[tuple[object, ...]] = []
        mappings: list[PreparationMapping] = []
        sources: dict[int, tuple[str, str]] = {}
        for service_key in services:
            service = conn.execute('SELECT * FROM utility_services WHERE key = ? AND active = 1', (service_key,)).fetchone()
            binding = self._binding(conn, household_id, service_key)
            if service is None or binding is None:
                raise MeteringStorageError('Inactive service or missing binding')
            bindings.append(binding)
            catalog.append(tuple(service))
            rows = {row['id']: row for row in conn.execute(
                "SELECT * FROM tariff_components WHERE service_key = ? AND active = 1 AND charge_kind = 'metered' ORDER BY id", (service_key,))}
            if {item.component_id for item in binding.components} != rows.keys():
                raise MeteringStorageError('Bindings must cover exactly active metered components')
            for item in binding.components:
                row = rows[item.component_id]
                legacy = conn.execute('SELECT * FROM meter_channels WHERE id = ?', (row['channel_id'],)).fetchone()
                source_snapshot = self._load(conn, item.stream_id)
                channel = next((c for c in source_snapshot.stream.channels if c.channel_id == item.channel_id), None)
                if (legacy is None or not legacy['active'] or legacy['service_key'] != service_key
                        or channel is None or source_snapshot.stream.household_id != household_id
                        or not legacy['unit'] or legacy['unit'] != channel.unit):
                    raise MeteringStorageError('Incompatible binding channel or unit')
                source = (item.stream_id, item.channel_id)
                if legacy['id'] in sources and sources[legacy['id']] != source:
                    raise MeteringStorageError('Conflicting sources for shared legacy channel')
                sources[legacy['id']] = source
                catalog.extend((tuple(row), tuple(legacy)))
                mappings.append(PreparationMapping(service_key, item.component_id, legacy['id'], item.stream_id, item.channel_id, service['account_key'] or service_key))
        selected = tuple(m for m in mappings if m.stream_id == stream_id)
        if {m.channel_id for m in selected} != {c.channel_id for c in snapshot.stream.channels}:
            raise MeteringStorageError('Every stream channel requires a legacy mapping')
        ids = {m.legacy_channel_id for m in selected}
        readings = tuple((row['period'], row['channel_id'], row['value']) for row in conn.execute(
            'SELECT * FROM meter_readings WHERE period IN (?, ?) ORDER BY period, channel_id', (previous, baseline_month)) if row['channel_id'] in ids)
        accounts = {m.account_key for m in selected}
        payments = tuple((row['id'], row['account_key'], row['amount']) for row in conn.execute(
            """SELECT p.* FROM account_payments p LEFT JOIN account_payment_reversals r ON r.payment_id = p.id
            WHERE p.period = ? AND r.payment_id IS NULL ORDER BY p.id""", (previous,))
            if row['account_key'] in accounts and Decimal(row['amount']) > 0)
        exists = conn.execute('SELECT 1 FROM periods WHERE period = ?', (previous,)).fetchone() is not None
        return PreparationFacts(current, previous, snapshot, tuple(bindings), tuple(catalog), tuple(mappings), exists, readings, payments,
                                self._activation_facts(conn, stream_id))

    @staticmethod
    def _create_stream(conn: sqlite3.Connection, stream: MeasurementStream, *, sync_legacy: bool = True) -> StreamSnapshot:
        if not conn.in_transaction:
            raise MeteringStorageError('Stream insertion requires a transaction')
        calculate_monthly_consumption(stream, (), '2000-01')
        SQLiteMetering._require_active_owner(conn, stream.household_id)
        conn.execute('INSERT INTO metering_streams(stream_id, household_id) VALUES (?, ?)', (stream.stream_id, stream.household_id))
        conn.executemany('INSERT INTO metering_channels VALUES (?, ?, ?, ?, ?)', [(stream.stream_id, channel.channel_id, channel.role, channel.unit, index) for index, channel in enumerate(stream.channels)])
        if sync_legacy and configuration.initialized(conn):
            configuration.sync_stream(conn, stream.stream_id)
        return StreamSnapshot(stream, (), 0)

    def create_stream(self, stream: MeasurementStream) -> StreamSnapshot:
        calculate_monthly_consumption(stream, (), '2000-01')
        with self._transaction(write=True) as conn:
            return self._create_stream(conn, stream)

    @staticmethod
    def _load(conn: sqlite3.Connection, stream_id: str) -> StreamSnapshot:
        row = SQLiteMetering._identity_row(conn, 'streams', 'stream_id', stream_id)
        stream = MeasurementStream(stream_id, row['household_id'], tuple(MeasurementChannel(channel['channel_id'], channel['role'], channel['unit']) for channel in conn.execute('SELECT * FROM metering_channels WHERE stream_id = ? ORDER BY sort_order', (stream_id,))))
        _revision(row['revision'])
        episodes: list[MeterEpisode] = []
        for episode in conn.execute('SELECT * FROM metering_episodes WHERE stream_id = ? ORDER BY opening_month, opening_sequence', (stream_id,)):
            opening = MeterBoundary(episode['opening_month'], episode['opening_sequence'])
            closing = None if episode['closing_month'] is None else MeterBoundary(episode['closing_month'], episode['closing_sequence'])
            if (episode['closing_month'] is None) != (episode['closing_sequence'] is None):
                raise MeteringStorageError('Incomplete closing boundary')
            months = {item['month']: [] for item in conn.execute('SELECT month FROM metering_reading_months WHERE episode_id = ?', (episode['episode_id'],))}
            opening_values: list[ChannelValue] = []
            closing_values: list[ChannelValue] = []
            for value in conn.execute('''SELECT v.* FROM metering_episode_values v
                LEFT JOIN metering_channels c ON c.stream_id = v.stream_id AND c.channel_id = v.channel_id
                WHERE v.episode_id = ? ORDER BY c.sort_order''', (episode['episode_id'],)):
                try:
                    number = Decimal(value['value'])
                except (InvalidOperation, TypeError, ValueError) as error:
                    raise MeteringStorageError('Malformed persisted Decimal') from error
                entry = ChannelValue(value['channel_id'], number)
                if value['stream_id'] != stream_id:
                    raise MeteringStorageError('Value belongs to wrong stream')
                if value['kind'] == 'opening' and value['month'] == opening.month:
                    opening_values.append(entry)
                elif value['kind'] == 'closing' and closing is not None and value['month'] == closing.month:
                    closing_values.append(entry)
                elif value['kind'] == 'monthly' and value['month'] in months:
                    months[value['month']].append(entry)
                else:
                    raise MeteringStorageError('Inconsistent persisted value kind or month')
            if closing is None and closing_values:
                raise MeteringStorageError('Unexpected closing values')
            episodes.append(MeterEpisode(episode['episode_id'], stream_id, opening, tuple(opening_values), closing, None if closing is None else tuple(closing_values), tuple(MonthlyReading(month, tuple(values)) for month, values in sorted(months.items()))))
        snapshot = StreamSnapshot(stream, tuple(episodes), row['revision'])
        try:
            calculate_monthly_consumption(stream, snapshot.episodes, '2000-01')
        except MeteringError as error:
            raise MeteringStorageError(str(error)) from error
        return snapshot

    def load_stream(self, stream_id: str) -> StreamSnapshot:
        with self._transaction() as conn:
            return self._load(conn, stream_id)

    def calculate_monthly_consumption(self, stream_id: str, month: str) -> MonthlyConsumption:
        with self._transaction() as conn:
            snapshot = self._load(conn, stream_id)
            return calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)

    @staticmethod
    def _expected(conn: sqlite3.Connection, stream_id: str, expected_revision: int) -> StreamSnapshot:
        _revision(expected_revision)
        snapshot = SQLiteMetering._load(conn, stream_id)
        SQLiteMetering._require_active_owner(conn, snapshot.stream.household_id)
        if snapshot.revision != expected_revision:
            raise MeteringConflictError('Stream revision changed')
        return snapshot

    @staticmethod
    def _boundary(snapshot: StreamSnapshot, month: str) -> MeterBoundary:
        # Validate the requested month before comparing it lexicographically.
        calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)
        boundaries = [boundary for episode in snapshot.episodes for boundary in (episode.opening, episode.closing) if boundary is not None]
        months = [boundary.month for boundary in boundaries] + [reading.month for episode in snapshot.episodes for reading in episode.readings]
        if months and month < max(months):
            raise MeteringStorageError('Boundary precedes persisted stream history')
        return MeterBoundary(month, 1 + max((boundary.sequence for boundary in boundaries if boundary.month == month), default=-1))

    @staticmethod
    def _write_values(conn: sqlite3.Connection, episode: MeterEpisode, kind: str, month: str, values: tuple[ChannelValue, ...]) -> None:
        conn.executemany('INSERT INTO metering_episode_values VALUES (?, ?, ?, ?, ?, ?)', [(episode.episode_id, episode.stream_id, kind, month, value.channel_id, str(value.value)) for value in values])

    @staticmethod
    def _candidate(snapshot: StreamSnapshot, episodes: tuple[MeterEpisode, ...], month: str) -> StreamSnapshot:
        calculate_monthly_consumption(snapshot.stream, episodes, month)
        return StreamSnapshot(snapshot.stream, episodes, snapshot.revision + 1)

    @staticmethod
    def _advance(conn: sqlite3.Connection, snapshot: StreamSnapshot) -> None:
        conn.execute('UPDATE metering_streams SET revision = ? WHERE stream_id = ?', (snapshot.revision, snapshot.stream.stream_id))

    def install(self, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], *, expected_revision: int) -> StreamSnapshot:
        _text(episode_id)
        with self._transaction(write=True) as conn:
            self._reject_activated(conn, stream_id)
            self._require_household_cutoff_authority(conn, stream_id, month)
            return self._install(conn, stream_id, episode_id, month, values, expected_revision)

    def _install(self, conn: sqlite3.Connection, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], expected_revision: int) -> StreamSnapshot:
        self._mutable_month(conn, stream_id, month)
        old = self._expected(conn, stream_id, expected_revision)
        if conn.execute('SELECT 1 FROM metering_episodes WHERE episode_id = ?', (episode_id,)).fetchone():
            raise MeteringConflictError('Episode identity already used')
        if any(episode.closing is None for episode in old.episodes):
            raise MeteringStorageError('Stream already has an open episode')
        episode = MeterEpisode(episode_id, stream_id, self._boundary(old, month), values)
        candidate = self._candidate(old, old.episodes + (episode,), month)
        conn.execute('INSERT INTO metering_episodes VALUES (?, ?, ?, ?, NULL, NULL)', (episode_id, stream_id, month, episode.opening.sequence))
        self._write_values(conn, episode, 'opening', month, values)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_stream_collection'").fetchone():
            # The successor cannot inherit the prior episode's system dormancy.
            conn.execute(
                'UPDATE household_stream_collection SET dormant_after_month=NULL,revision=revision+1 '
                'WHERE stream_id=? AND dormant_after_month IS NOT NULL', (stream_id,),
            )
        self._advance(conn, candidate)
        return candidate

    def remove(self, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], *, expected_revision: int) -> StreamSnapshot:
        with self._transaction(write=True) as conn:
            self._reject_activated(conn, stream_id)
            self._require_terminal_endpoint(conn, self._load(conn, stream_id), month, episode_id)
            self._require_household_cutoff_authority(conn, stream_id, month)
            return self._remove(conn, stream_id, episode_id, month, values, expected_revision)

    def _remove(self, conn: sqlite3.Connection, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], expected_revision: int) -> StreamSnapshot:
        self._mutable_month(conn, stream_id, month)
        old = self._expected(conn, stream_id, expected_revision)
        episode = next((item for item in old.episodes if item.episode_id == episode_id and item.closing is None), None)
        if episode is None:
            raise MeteringStorageError('Removal requires the named open episode')
        boundary = self._boundary(old, month)
        closed = replace(episode, closing=boundary, closing_values=values, readings=tuple(reading for reading in episode.readings if reading.month != month))
        candidate = self._candidate(old, tuple(closed if item.episode_id == episode_id else item for item in old.episodes), month)
        final = {value.channel_id: value.value for value in values}
        for reading in episode.readings:
            if reading.month == month:
                for value in reading.values:
                    if value.channel_id not in final or final[value.channel_id] < value.value:
                        raise MeteringStorageError('Final reading precedes saved month-end reading')
        conn.execute('DELETE FROM metering_episode_values WHERE episode_id = ? AND kind = ? AND month = ?', (episode_id, 'monthly', month))
        conn.execute('DELETE FROM metering_reading_months WHERE episode_id = ? AND month = ?', (episode_id, month))
        conn.execute('UPDATE metering_episodes SET closing_month = ?, closing_sequence = ? WHERE episode_id = ?', (month, boundary.sequence, episode_id))
        self._write_values(conn, closed, 'closing', month, values)
        self._advance(conn, candidate)
        return candidate

    def save_monthly_reading(self, stream_id: str, episode_id: str, reading: MonthlyReading, *, expected_revision: int) -> StreamSnapshot:
        with self._transaction(write=True) as conn:
            self._reject_activated(conn, stream_id)
            self._require_terminal_endpoint(conn, self._load(conn, stream_id), reading.month, episode_id)
            self._require_household_cutoff_authority(conn, stream_id, reading.month)
            return self._save_monthly_reading(conn, stream_id, episode_id, reading, expected_revision)

    def _save_monthly_reading(self, conn: sqlite3.Connection, stream_id: str, episode_id: str, reading: MonthlyReading, expected_revision: int) -> StreamSnapshot:
        self._mutable_month(conn, stream_id, reading.month)
        old = self._expected(conn, stream_id, expected_revision)
        episode = next((item for item in old.episodes if item.episode_id == episode_id), None)
        if episode is None:
            raise MeteringUnknownIdentityError('Unknown episode for stream')
        updated = replace(episode, readings=tuple(sorted(tuple(item for item in episode.readings if item.month != reading.month) + (reading,), key=lambda item: item.month)))
        candidate = self._candidate(old, tuple(updated if item.episode_id == episode_id else item for item in old.episodes), reading.month)
        conn.execute('DELETE FROM metering_episode_values WHERE episode_id = ? AND kind = ? AND month = ?', (episode_id, 'monthly', reading.month))
        conn.execute('INSERT OR IGNORE INTO metering_reading_months VALUES (?, ?)', (episode_id, reading.month))
        self._write_values(conn, updated, 'monthly', reading.month, reading.values)
        self._advance(conn, candidate)
        return candidate


    @staticmethod
    def _activation_facts(conn: sqlite3.Connection, stream_id: str) -> tuple[tuple[object, ...], ...]:
        if not enabled(conn):
            return ()
        return tuple(tuple(row) for table, order in (('activations', 'stream_id'), ('active_services', 'service_key'), ('legacy_channels', 'legacy_channel_id'))
                     for row in conn.execute(f'SELECT * FROM metering_{table} WHERE stream_id = ? ORDER BY {order}', (stream_id,)))

    @staticmethod
    def _require_terminal_endpoint(
        conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, episode_id: str | None = None,
    ) -> None:
        terminal = terminal_month_before_write(conn, snapshot, month, episode_id, provider_gap_only=True)
        if terminal is not None:
            raise MeteringStorageError(f'Complete final readings for {terminal} in the household meter or period workflow')

    @staticmethod
    def _require_household_cutoff_authority(conn: sqlite3.Connection, stream_id: str, month: str) -> None:
        if ended_canonical_stream(conn, stream_id, month):
            raise MeteringStorageError('Provider cutoff requires the household meter or period workflow')

    @staticmethod
    def _reject_activated(conn: sqlite3.Connection, stream_id: str) -> None:
        SQLiteMetering._reject_migrated(conn, stream_id)
        if enabled(conn) and conn.execute('SELECT 1 FROM metering_activations WHERE stream_id = ?', (stream_id,)).fetchone():
            raise MeteringStorageError('Activated stream requires the trusted operation or period workflow')

    @staticmethod
    def _reject_migrated(conn: sqlite3.Connection, stream_id: str) -> None:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_migration_streams'").fetchone() and conn.execute('SELECT 1 FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.stream_id=? AND r.completed=1', (stream_id,)).fetchone():
            raise MeteringStorageError('Migrated stream requires the household workspace')

    @staticmethod
    def _mutable_month(conn: sqlite3.Connection, stream_id: str, month: str) -> None:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_migration_streams'").fetchone():
            migrated = conn.execute('SELECT s.cutover_month FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.stream_id=? AND r.completed=1', (stream_id,)).fetchone()
            if migrated:
                if month < migrated[0]:
                    raise MeteringStorageError('Month precedes migration cutover')
                return
        if not enabled(conn):
            return
        activation = conn.execute('SELECT first_month FROM metering_activations WHERE stream_id = ?', (stream_id,)).fetchone()
        if activation and (month < activation['first_month'] or conn.execute('SELECT 1 FROM periods WHERE period = ?', (month,)).fetchone()):
            raise MeteringStorageError('Activated submitted months are immutable')

    def _activate(self, conn: sqlite3.Connection, facts: PreparationFacts, month: str, source: str) -> None:
        stream = facts.snapshot.stream
        if facts.activation_facts or facts.snapshot.episodes:
            raise MeteringConflictError('Stream already adopted or has history')
        if conn.execute('SELECT 1 FROM periods WHERE period = ?', (month,)).fetchone():
            raise MeteringConflictError('First accounting month already submitted')
        if any(item.stream_id != stream.stream_id for binding in facts.bindings for item in binding.components):
            raise MeteringStorageError('Adoption requires one complete stream per service')
        selected = {item.legacy_channel_id: item for item in facts.mappings}
        # Global charge/channel identities cannot belong to two households.
        for binding in facts.bindings:
            active_ids = {row[0] for row in conn.execute('SELECT id FROM meter_channels WHERE service_key = ? AND active = 1', (binding.service_key,))}
            if active_ids != {m.legacy_channel_id for m in facts.mappings if m.service_key == binding.service_key}:
                raise MeteringStorageError('Adoption requires complete active channel closure')
            if conn.execute('SELECT 1 FROM metering_active_services WHERE service_key = ?', (binding.service_key,)).fetchone():
                raise MeteringConflictError('Service already adopted')
        if len(selected) != len(stream.channels):
            raise MeteringStorageError('Channel mapping must be one to one')
        for item in selected.values():
            row = conn.execute('SELECT key, title, unit FROM meter_channels WHERE id = ?', (item.legacy_channel_id,)).fetchone()
            channel = next(c for c in stream.channels if c.channel_id == item.channel_id)
            if channel.role not in (row['key'], row['title']) or channel.unit != row['unit']:
                raise MeteringStorageError('Channel roles or units do not match')
        conn.execute('INSERT INTO metering_activations VALUES (?, ?, ?, ?)', (stream.stream_id, stream.household_id, month, source))
        conn.executemany('INSERT INTO metering_active_services VALUES (?, ?, ?)', [(b.service_key, stream.household_id, stream.stream_id) for b in facts.bindings])
        conn.executemany('INSERT INTO metering_legacy_channels VALUES (?, ?, ?, ?)', [(m.legacy_channel_id, m.service_key, m.stream_id, m.channel_id) for m in selected.values()])

    @staticmethod
    def applicable(conn: sqlite3.Connection, period: str) -> tuple[sqlite3.Row, ...]:
        if not enabled(conn):
            return ()
        return tuple(conn.execute('''SELECT s.service_key, a.* FROM metering_active_services s
            JOIN metering_activations a ON a.stream_id=s.stream_id WHERE a.first_month <= ? ORDER BY s.service_key''', (period,)))

    @classmethod
    def archived_period_services(cls, conn: sqlite3.Connection, period: str) -> frozenset[str]:
        archived = cls.archived_households(conn)
        return frozenset(row['service_key'] for row in cls.applicable(conn, period)
                         if row['household_id'] in archived)

    @staticmethod
    def month_end(snapshot: StreamSnapshot, period: str) -> MeterEpisode | None:
        return next((e for e in snapshot.episodes if e.opening.month <= period and (e.closing is None or e.closing.month > period)), None)

    def period_context(self, conn: sqlite3.Connection, period: str, clock: Callable[[], date]) -> tuple[object, ...] | None:
        rows = self.applicable(conn, period)
        if not rows:
            return None
        identities = sorted({row['stream_id'] for row in rows})
        services = {row['service_key'] for row in rows}
        catalog = tuple(tuple(row) for table, order in (('utility_services', 'key'), ('meter_channels', 'id'), ('tariff_components', 'id'))
                        for row in conn.execute(f'SELECT * FROM {table} ORDER BY {order}')
                        if (row['key'] if table == 'utility_services' else row['service_key']) in services)
        rates = tuple(tuple(row) for row in conn.execute('SELECT r.* FROM tariff_rates r JOIN tariff_components t ON t.id=r.component_id ORDER BY r.component_id,r.effective_from') if conn.execute('SELECT service_key FROM tariff_components WHERE id=?', (row['component_id'],)).fetchone()[0] in services)
        defaults = tuple(tuple(row) for row in conn.execute('SELECT q.* FROM quantity_defaults q JOIN tariff_components t ON t.id=q.component_id ORDER BY q.component_id') if conn.execute('SELECT service_key FROM tariff_components WHERE id=?', (row['component_id'],)).fetchone()[0] in services)
        context = (period, clock().strftime('%Y-%m'), tuple(tuple(row) for row in rows),
                tuple((self._load(conn, identity), self._activation_facts(conn, identity)) for identity in identities), catalog, rates, defaults,
                tuple(self._binding(conn, row['household_id'], row['service_key']) for row in rows))
        archived = self.archived_households(conn) & {row['household_id'] for row in rows}
        return (*context, archived) if archived else context


@contextmanager
def authorized_write(conn: sqlite3.Connection, period: str, services: tuple[str, ...], purpose: str) -> Iterator[None]:
    """Only an already-held write transaction can own these transient SQL rows."""
    if not conn.in_transaction:
        raise MeteringStorageError('Metering scope requires an open transaction')
    if not enabled(conn):
        yield
        return
    if conn.execute('SELECT 1 FROM metering_write_scope').fetchone():
        raise MeteringStorageError('Unexpected persisted or nested metering write scope')
    conn.executemany('INSERT INTO metering_write_scope VALUES (?, ?, ?)', [(key, period, purpose) for key in services])
    try:
        yield
    finally:
        conn.execute('DELETE FROM metering_write_scope')
