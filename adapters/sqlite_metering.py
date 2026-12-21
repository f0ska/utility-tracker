"""Transactional SQLite storage for measurement streams and episodes."""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from decimal import Decimal, InvalidOperation

import db
import db_utility_configuration as configuration
from adapters.metering_authority import completed_stream_migration, reject_activated
from adapters.provider_availability import (
    ended_canonical_stream,
    household_endpoint_owned,
    terminal_month_before_write,
)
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
    Household,
    MeteringConflictError,
    MeteringStorageError,
    MeteringUnknownIdentityError,
    StreamSnapshot,
    Supplier,
    SupplierAccount,
)
from db_metering import enabled, initialize


def assert_dated_observation_order(
    conn: sqlite3.Connection, household: str, stream: str, episode: str, day: str,
    values: tuple[ChannelValue, ...],
) -> None:
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_terminal_settlements'",
    ).fetchone():
        return
    by_channel = {value.channel_id: value.value for value in values}
    for channel, observed_day, raw in conn.execute(
        "SELECT json_extract(o.value,'$.channel_id'),json_extract(o.value,'$.date'),json_extract(o.value,'$.value') "
        "FROM household_terminal_settlements t,json_each(t.payload,'$.observations') o "
        "WHERE t.household_id=? AND json_extract(o.value,'$.stream_id')=? "
        "AND json_extract(o.value,'$.episode_id')=?",
        (household, stream, episode),
    ):
        value = by_channel.get(channel)
        if value is not None and (
            (observed_day <= day and Decimal(raw) > value)
            or (observed_day >= day and Decimal(raw) < value)
        ):
            raise MeteringStorageError('Reading conflicts with a dated terminal observation')


def _text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise MeteringStorageError('Identities, names, roles and units must be nonempty strings')


def _revision(value: int) -> None:
    if type(value) is not int or value < 0:
        raise MeteringStorageError('Revision must be a nonnegative integer')


class SQLiteMetering:
    def __init__(
        self, connection_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = db.get_connection,
        *, household_monthly_guard: Callable[[sqlite3.Connection, StreamSnapshot, str, MonthlyReading], Callable[[], None]] | None = None,
    ):
        self.connection_factory = connection_factory
        self._household_monthly_guard = household_monthly_guard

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
            reject_activated(conn, stream_id)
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
            reject_activated(conn, stream_id)
            snapshot = self._load(conn, stream_id)
            self._require_terminal_endpoint(conn, snapshot, month, episode_id)
            if household_endpoint_owned(conn, snapshot.stream.household_id, stream_id) and any(
                reading.month == month for episode in snapshot.episodes if episode.episode_id == episode_id
                for reading in episode.readings
            ):
                raise MeteringStorageError('Household endpoints require the household meter workflow')
            self._require_household_cutoff_authority(conn, stream_id, month)
            return self._remove(conn, stream_id, episode_id, month, values, expected_revision)

    def _remove(self, conn: sqlite3.Connection, stream_id: str, episode_id: str, month: str, values: tuple[ChannelValue, ...], expected_revision: int, *, observed_on: str | None = None) -> StreamSnapshot:
        self._mutable_month(conn, stream_id, month)
        old = self._expected(conn, stream_id, expected_revision)
        episode = next((item for item in old.episodes if item.episode_id == episode_id and item.closing is None), None)
        if episode is None:
            raise MeteringStorageError('Removal requires the named open episode')
        boundary = self._boundary(old, month)
        closed = replace(episode, closing=boundary, closing_values=values, readings=tuple(reading for reading in episode.readings if reading.month != month))
        candidate = self._candidate(old, tuple(closed if item.episode_id == episode_id else item for item in old.episodes), month)
        assert_dated_observation_order(conn, old.stream.household_id, stream_id, episode_id, observed_on or month + '-32', values)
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
            reject_activated(conn, stream_id)
            snapshot = self._expected(conn, stream_id, expected_revision)
            self._require_terminal_endpoint(conn, snapshot, reading.month, episode_id)
            before_commit = None
            if household_endpoint_owned(conn, snapshot.stream.household_id, stream_id):
                if self._household_monthly_guard is None:
                    self._require_household_cutoff_authority(conn, stream_id, reading.month)
                    raise MeteringStorageError('Household readings require the trusted household workflow')
                before_commit = self._household_monthly_guard(conn, snapshot, episode_id, reading)
            saved = self._save_monthly_reading(conn, stream_id, episode_id, reading, expected_revision)
            if before_commit is not None:
                before_commit()
            return saved

    def _save_monthly_reading(self, conn: sqlite3.Connection, stream_id: str, episode_id: str, reading: MonthlyReading, expected_revision: int) -> StreamSnapshot:
        self._mutable_month(conn, stream_id, reading.month)
        old = self._expected(conn, stream_id, expected_revision)
        episode = next((item for item in old.episodes if item.episode_id == episode_id), None)
        if episode is None:
            raise MeteringUnknownIdentityError('Unknown episode for stream')
        updated = replace(episode, readings=tuple(sorted(tuple(item for item in episode.readings if item.month != reading.month) + (reading,), key=lambda item: item.month)))
        candidate = self._candidate(old, tuple(updated if item.episode_id == episode_id else item for item in old.episodes), reading.month)
        assert_dated_observation_order(conn, old.stream.household_id, stream_id, episode_id, reading.month + '-32', reading.values)
        conn.execute('DELETE FROM metering_episode_values WHERE episode_id = ? AND kind = ? AND month = ?', (episode_id, 'monthly', reading.month))
        conn.execute('INSERT OR IGNORE INTO metering_reading_months VALUES (?, ?)', (episode_id, reading.month))
        self._write_values(conn, updated, 'monthly', reading.month, reading.values)
        self._advance(conn, candidate)
        return candidate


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
    def _mutable_month(conn: sqlite3.Connection, stream_id: str, month: str) -> None:
        migrated = completed_stream_migration(conn, stream_id)
        if migrated is not None:
            if month < migrated[1]:
                raise MeteringStorageError('Month precedes migration cutover')
            return
        if not enabled(conn):
            return
        activation = conn.execute('SELECT first_month FROM metering_activations WHERE stream_id = ?', (stream_id,)).fetchone()
        if activation and (month < activation['first_month'] or conn.execute('SELECT 1 FROM periods WHERE period = ?', (month,)).fetchone()):
            raise MeteringStorageError('Activated submitted months are immutable')
