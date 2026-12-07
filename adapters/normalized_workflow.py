from datetime import date
from decimal import Decimal

import db
from adapters.metering_provenance import encode_episode, read_episode
from adapters.sqlite_catalog_reader import load_utility_definition
from adapters.sqlite_metering import SQLiteMetering, authorized_write
from core.metering import ChannelValue, MonthlyReading
from core.period_workflow import (
    EpisodeChargeProvenance,
    MeterReadingSnapshot,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
    validate_period,
)
from db_metering import enabled
from db_migrations import decimal_text


class SQLiteNormalizedPeriodWorkflow:
    """Calculate and atomically persist partial normalized period updates."""

    def __init__(self, connection_factory=db.get_connection, clock=date.today):
        self.connection_factory = connection_factory
        self.clock = clock
        self.metering = SQLiteMetering(connection_factory)

    def save(self, period, utilities, *, expected_metering_context=None):
        validate_period(period)
        utilities = tuple(utilities)
        self._validate_unique_inputs(utilities)
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute(
                    "SELECT 1 FROM periods WHERE period = ?", (period,)
                ).fetchone():
                    raise PeriodCalculationError(f"Period already exists: {period}")
                context = self.metering.period_context(conn, period, self.clock)
                if context != expected_metering_context:
                    raise PeriodCalculationError('Missing or stale metering form context')
                archived = self.metering.archived_period_services(conn, period)
                if any(item.service_key in archived for item in utilities):
                    raise PeriodCalculationError('Послуга належить архівованій оселі')
                activated = tuple(row for row in self.metering.applicable(conn, period)
                                  if row['service_key'] not in archived)
                self._save_endpoints(conn, period, utilities, activated)
                supplied = {item.service_key: item for item in utilities}
                for row in activated:
                    supplied.setdefault(row['service_key'], UtilityPeriodInput(row['service_key']))
                with authorized_write(conn, period, tuple(supplied), 'episode_save'):
                    results = self._save_inputs(conn, period, tuple(supplied.values()))
                conn.commit()
                return results
            except Exception:
                conn.rollback()
                raise

    def amend_period_inputs(self, period, utilities):
        """Reject mutations of submitted historical inputs."""
        validate_period(period)
        with self.connection_factory() as conn:
            if not conn.execute(
                "SELECT 1 FROM periods WHERE period = ?", (period,)
            ).fetchone():
                raise PeriodCalculationError(f"Unknown period: {period}")
        raise PeriodCalculationError(
            f"Historical period inputs are immutable: {period}"
        )

    @staticmethod
    def _validate_unique_inputs(utilities):
        service_keys = [item.service_key for item in utilities]
        if len(service_keys) != len(set(service_keys)):
            raise PeriodCalculationError("Utility inputs must be unique")

    def _save_inputs(self, conn, period, utilities):
        return tuple(self._persist_utility(conn, period, item) for item in utilities)

    def recalculate_existing_charge(self, conn, period, service_key):
        """Recalculate one charge inside the caller's open transaction."""
        if not conn.execute(
            "SELECT 1 FROM charges WHERE period = ? AND service_key = ?",
            (period, service_key),
        ).fetchone():
            raise PeriodCalculationError(
                f"Unknown utility charge: {period}/{service_key}"
            )
        provenance = read_episode(conn, period, service_key)
        with authorized_write(conn, period, (service_key,), 'provenance_correction'):
            return self._persist_utility(conn, period, UtilityPeriodInput(service_key), correction=True, provenance=provenance)

    def add_to_latest_period(self, conn, service_key):
        """Add a newly configured non-metered utility to the active period."""
        period = conn.execute(
            "SELECT period FROM periods ORDER BY period DESC LIMIT 1"
        ).fetchone()
        if period is None:
            return None
        if conn.execute("""
            SELECT 1 FROM charges WHERE period = ? AND service_key = ?
        """, (period["period"], service_key)).fetchone():
            return None
        return self._persist_utility(
            conn, period["period"], UtilityPeriodInput(service_key),
        )

    def record_billed(self, period, billed_updates):
        self.update_charges(period, billed_updates=billed_updates)

    def update_charges(self, period, billed_updates=()):
        """Atomically update provider amounts for existing charges."""
        validate_period(period)
        billed_updates = tuple(billed_updates)
        _validate_unique_services(billed_updates, "Billed utilities")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for update in billed_updates:
                    update.validate()
                    self._update_existing_charge(
                        conn, period, update.service_key,
                        "billed = ?", (decimal_text(update.amount),),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _update_existing_charge(conn, period, service_key, assignments, values):
        cursor = conn.execute(
            f"UPDATE charges SET {assignments} WHERE period = ? AND service_key = ?",
            (*values, period, service_key),
        )
        if cursor.rowcount != 1:
            raise PeriodCalculationError(
                f"Unknown utility charge: {period}/{service_key}"
            )

    def _persist_utility(self, conn, period, period_input, *, correction=False, provenance=None):
        _validate_update_values(period_input)
        definition = load_utility_definition(conn, period_input.service_key)
        if not definition or not definition.active:
            raise PeriodCalculationError(
                f"Unknown active utility: {period_input.service_key}"
            )

        channel_ids = {
            row["key"]: row["id"] for row in conn.execute("""
                SELECT id, key FROM meter_channels
                WHERE service_key = ? AND active = 1
            """, (period_input.service_key,))
        }
        component_ids = {
            row["key"]: row["id"] for row in conn.execute("""
                SELECT id, key FROM tariff_components
                WHERE service_key = ? AND active = 1
            """, (period_input.service_key,))
        }
        activation = next((row for row in self.metering.applicable(conn, period) if row['service_key'] == period_input.service_key), None)
        episode_source = provenance is not None or (not correction and activation is not None)
        current_readings = {} if episode_source else self._current_readings(conn, period, channel_ids)
        current_quantities = self._current_quantities(conn, period, component_ids)
        defaults = self._quantity_defaults(conn, component_ids)
        if not episode_source:
            current_readings.update(_input_values(period_input.readings))
        current_quantities.update(_input_values(period_input.quantities))
        for key, value in defaults.items():
            current_quantities.setdefault(key, value)
        previous = self._previous_readings(conn, period, channel_ids)
        effective_input = UtilityPeriodInput(
            service_key=period_input.service_key,
            readings=tuple(NamedValue(key, value) for key, value in current_readings.items()),
            quantities=tuple(NamedValue(key, value) for key, value in current_quantities.items()),
            billed=period_input.billed,
        )
        if episode_source:
            if correction:
                assert provenance is not None
                components = self._component_identity(conn, period_input.service_key, provenance)
                if components != provenance.components:
                    raise PeriodCalculationError('Saved measurement source is incompatible with correction')
                calculation = calculate_utility_period(period, definition, effective_input, metered_quantities=provenance.metered_quantities)
            else:
                assert activation is not None
                preview = self.metering._calculate_service_period(conn, activation['household_id'], period, effective_input)
                calculation = preview.calculation
                snapshot = preview.streams[0]
                active = self.metering.month_end(snapshot, period)
                endpoint = () if active is None else next((r.values for r in active.readings if r.month == period), ())
                aliases = tuple((row['id'], row['key'], row['title'], row['unit'], row['channel_id']) for row in conn.execute(
                    'SELECT c.id,c.key,c.title,c.unit,l.channel_id FROM metering_legacy_channels l JOIN meter_channels c ON c.id=l.legacy_channel_id WHERE l.service_key=? ORDER BY c.sort_order,c.id', (period_input.service_key,)))
                by_source = {alias[4]: alias for alias in aliases}
                provenance = EpisodeChargeProvenance(
                    activation['household_id'], snapshot.stream, snapshot.episodes, activation['first_month'], snapshot.revision,
                    self._component_identity(conn, period_input.service_key),
                    aliases,
                    tuple(NamedValue(c.channel_id, c.quantity) for c in preview.consumptions[0].channels),
                    preview.metered_quantities, active.episode_id if active else None,
                    tuple(MeterReadingSnapshot(by_source[v.channel_id][1], by_source[v.channel_id][2], by_source[v.channel_id][3], v.value) for v in endpoint),
                )
        else:
            calculation = calculate_utility_period(
                period, definition, effective_input,
                tuple(NamedValue(key, value) for key, value in previous.items()),
            )

        conn.execute("INSERT OR IGNORE INTO periods(period) VALUES (?)", (period,))
        if not episode_source:
            self._write_values(conn, period, "meter_readings", "channel_id", channel_ids, period_input.readings)
        self._write_values(
            conn, period, "charge_quantities", "component_id", component_ids,
            effective_input.quantities,
        )
        billed = period_input.billed.value if period_input.billed else None
        # paid/status are inert compatibility values required by the pre-ledger
        # physical schema; runtime financial authority lives in ledger tables.
        conn.execute("""
            INSERT INTO charges(period, service_key, calculated, billed, paid, status)
            VALUES (?, ?, ?, ?, '0', 0)
            ON CONFLICT(period, service_key) DO UPDATE SET
                calculated = excluded.calculated,
                billed = CASE WHEN ? THEN excluded.billed ELSE charges.billed END
        """, (
            period, period_input.service_key,
            decimal_text(calculation.total) if calculation else None,
            decimal_text(billed), int(period_input.billed is not None),
        ))
        self._write_charge_lines(conn, period, definition, calculation)
        if enabled(conn) and not correction:
            payload = encode_episode(provenance, period) if provenance is not None else '{}'
            conn.execute('INSERT INTO metering_charge_provenance VALUES (?, ?, ?, 1, ?)',
                         (period, period_input.service_key, 'episodes' if episode_source else 'legacy',
                          payload))
        return calculation

    @staticmethod
    def _component_identity(conn, service_key, provenance=None):
        if provenance is None:
            sources = {row['component_id']: row['channel_id'] for row in conn.execute(
                'SELECT c.* FROM metering_component_bindings c JOIN metering_active_services s ON s.service_key=c.service_key AND s.household_id=c.household_id WHERE c.service_key=?', (service_key,))}
        else:
            sources = {item[0]: item[4] for item in provenance.components}
        return tuple((row['id'], row['key'], row['charge_kind'], row['channel_id'], sources.get(row['id']))
                     for row in conn.execute('SELECT * FROM tariff_components WHERE service_key=? AND active=1 ORDER BY id', (service_key,)))

    def _save_endpoints(self, conn, period, utilities, activated):
        supplied = {item.service_key: item for item in utilities}
        endpoints = {}
        for row in activated:
            snapshot = self.metering._load(conn, row['stream_id'])
            active = self.metering.month_end(snapshot, period)
            item = supplied.get(row['service_key'], UtilityPeriodInput(row['service_key']))
            _validate_update_values(item)
            values = _input_values(item.readings)
            channels = {m['key']:m['channel_id'] for m in conn.execute('SELECT l.channel_id, c.key FROM metering_legacy_channels l JOIN meter_channels c ON c.id=l.legacy_channel_id WHERE l.service_key=?', (row['service_key'],))}
            expected = set(channels) if active else set()
            if set(values) != expected or any(v is None for v in values.values()):
                raise PeriodCalculationError('Complete current episode endpoints required')
            if active:
                parsed = tuple(ChannelValue(c.channel_id, values[next(key for key, identity in channels.items() if identity == c.channel_id)]) for c in snapshot.stream.channels)
                prior = endpoints.get(row['stream_id'])
                if prior is not None and prior[1] != parsed:
                    raise PeriodCalculationError('Conflicting aliases for shared stream')
                endpoints[row['stream_id']] = (snapshot, parsed, active)
        for stream_id, (snapshot, values, active) in endpoints.items():
            self.metering._save_monthly_reading(conn, stream_id, active.episode_id, MonthlyReading(period, values), snapshot.revision)

    @staticmethod
    def _write_charge_lines(conn, period, definition, calculation):
        conn.execute(
            "DELETE FROM charge_lines WHERE period = ? AND service_key = ?",
            (period, definition.key),
        )
        if calculation is None:
            return
        components = {component.key: component for component in definition.components}
        for index, line in enumerate(calculation.lines):
            component = components[line.name]
            conn.execute("""
                INSERT INTO charge_lines
                    (period, service_key, line_index, component_key, title,
                     charge_kind, unit, quantity, rate, amount, interval_start,
                     interval_end)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                period, definition.key, index, component.key, component.title,
                component.kind.value, component.unit,
                decimal_text(line.consumption), decimal_text(line.rate),
                decimal_text(line.amount), line.interval_start, line.interval_end,
            ))

    @staticmethod
    def _current_readings(conn, period, ids):
        return _period_values(conn, period, "meter_readings", "channel_id", ids)

    @staticmethod
    def _current_quantities(conn, period, ids):
        return _period_values(conn, period, "charge_quantities", "component_id", ids)

    @staticmethod
    def _previous_readings(conn, period, channel_ids):
        values = {}
        for key, channel_id in channel_ids.items():
            row = conn.execute("""
                SELECT value FROM meter_readings
                WHERE channel_id = ? AND period < ?
                ORDER BY period DESC LIMIT 1
            """, (channel_id, period)).fetchone()
            values[key] = Decimal(row["value"]) if row else None
        return values

    @staticmethod
    def _quantity_defaults(conn, component_ids):
        return _period_values_by_id(
            conn, "quantity_defaults", "component_id", component_ids
        )

    @staticmethod
    def _write_values(conn, period, table, id_column, ids, values):
        for item in values:
            item_id = ids.get(item.key)
            if item_id is None:
                raise PeriodCalculationError(f"Unknown value key: {item.key}")
            if table == "meter_readings":
                later = conn.execute("""
                    SELECT 1 FROM meter_readings
                    WHERE channel_id = ? AND period > ? LIMIT 1
                """, (item_id, period)).fetchone()
                if later:
                    raise PeriodCalculationError(
                        f"Cannot change a reading with later history: {item.key}"
                    )
            if item.value is None:
                conn.execute(
                    f"DELETE FROM {table} WHERE period = ? AND {id_column} = ?",
                    (period, item_id),
                )
            else:
                conn.execute(f"""
                    INSERT INTO {table}(period, {id_column}, value) VALUES (?, ?, ?)
                    ON CONFLICT(period, {id_column}) DO UPDATE SET value = excluded.value
                """, (period, item_id, decimal_text(item.value)))


def _input_values(values):
    return {item.key: item.value for item in values}


def _validate_unique_services(updates, label):
    service_keys = [update.service_key for update in updates]
    if len(service_keys) != len(set(service_keys)):
        raise PeriodCalculationError(f"{label} must be unique")


def _validate_update_values(period_input):
    for label, values in (
        ("reading", period_input.readings),
        ("quantity", period_input.quantities),
    ):
        keys = [item.key for item in values]
        if len(keys) != len(set(keys)):
            raise PeriodCalculationError(f"Duplicate {label} value")
    if period_input.billed and period_input.billed.value is not None:
        billed = period_input.billed.value
        if not billed.is_finite() or billed < 0:
            raise PeriodCalculationError("Billed amount must be finite and non-negative")


def _period_values(conn, period, table, id_column, ids):
    by_id = {value: key for key, value in ids.items()}
    if not by_id:
        return {}
    placeholders = ", ".join("?" for _item in by_id)
    rows = conn.execute(
        f"SELECT {id_column}, value FROM {table} "
        f"WHERE period = ? AND {id_column} IN ({placeholders})",
        (period, *by_id),
    )
    return {by_id[row[id_column]]: Decimal(row["value"]) for row in rows}


def _period_values_by_id(conn, table, id_column, ids):
    by_id = {value: key for key, value in ids.items()}
    if not by_id:
        return {}
    placeholders = ", ".join("?" for _item in by_id)
    rows = conn.execute(
        f"SELECT {id_column}, value FROM {table} "
        f"WHERE {id_column} IN ({placeholders})", tuple(by_id),
    )
    return {by_id[row[id_column]]: Decimal(row["value"]) for row in rows}
