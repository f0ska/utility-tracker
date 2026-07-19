from decimal import Decimal

import db
from adapters.sqlite_catalog import LEGACY_SERVICE_KEYS, load_utility_definition
from core.catalog import ChargeKind
from core.period_workflow import (
    ChargeLineSnapshot,
    PeriodCalculationError,
    NamedValue,
    PaymentUpdate,
    UtilityPeriodInput,
    calculate_utility_period,
    validate_period,
)
from db_migrations import decimal_text


class SQLiteNormalizedPeriodWorkflow:
    """Calculate and atomically persist partial normalized period updates."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def save(self, period, utilities):
        validate_period(period)
        utilities = tuple(utilities)
        service_keys = [item.service_key for item in utilities]
        if len(service_keys) != len(set(service_keys)):
            raise PeriodCalculationError("Utility inputs must be unique")

        with self.connection_factory() as conn:
            try:
                results = tuple(
                    self._save_utility(conn, period, item) for item in utilities
                )
                conn.commit()
                return results
            except Exception:
                conn.rollback()
                raise

    def record_payments(self, period, payments):
        validate_period(period)
        payments = tuple(payments)
        service_keys = [payment.service_key for payment in payments]
        if len(service_keys) != len(set(service_keys)):
            raise PeriodCalculationError("Payment utilities must be unique")
        with self.connection_factory() as conn:
            try:
                for payment in payments:
                    payment.validate()
                    cursor = conn.execute("""
                        UPDATE charges
                        SET paid = ?, status = ?, paid_date = ?
                        WHERE period = ? AND service_key = ?
                    """, (
                        decimal_text(payment.amount), int(payment.status),
                        payment.paid_date, period, payment.service_key,
                    ))
                    if cursor.rowcount != 1:
                        raise PeriodCalculationError(
                            f"Unknown utility charge: {period}/{payment.service_key}"
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _save_utility(self, conn, period, period_input):
        _validate_update_values(period_input)
        if period_input.service_key in LEGACY_SERVICE_KEYS:
            raise PeriodCalculationError(
                f"Legacy-owned utility cannot use normalized writes yet: "
                f"{period_input.service_key}"
            )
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
        current_readings = self._current_readings(conn, period, channel_ids)
        current_quantities = self._current_quantities(conn, period, component_ids)
        current_readings.update(_input_values(period_input.readings))
        current_quantities.update(_input_values(period_input.quantities))
        previous = self._previous_readings(conn, period, channel_ids)
        effective_input = UtilityPeriodInput(
            service_key=period_input.service_key,
            readings=tuple(NamedValue(key, value) for key, value in current_readings.items()),
            quantities=tuple(NamedValue(key, value) for key, value in current_quantities.items()),
            billed=period_input.billed,
        )
        calculation = calculate_utility_period(
            period, definition, effective_input,
            tuple(NamedValue(key, value) for key, value in previous.items()),
        )

        conn.execute("INSERT OR IGNORE INTO periods(period) VALUES (?)", (period,))
        self._write_values(conn, period, "meter_readings", "channel_id", channel_ids, period_input.readings)
        self._write_values(conn, period, "charge_quantities", "component_id", component_ids, period_input.quantities)
        billed = period_input.billed.value if period_input.billed else None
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
        return calculation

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
                     charge_kind, unit, quantity, rate, amount)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                period, definition.key, index, component.key, component.title,
                component.kind.value, component.unit,
                decimal_text(line.consumption), decimal_text(line.rate),
                decimal_text(line.amount),
            ))

    def get_charge_lines(self, period, service_key):
        validate_period(period)
        with self.connection_factory() as conn:
            return tuple(
                ChargeLineSnapshot(
                    component_key=row["component_key"], title=row["title"],
                    kind=ChargeKind(row["charge_kind"]),
                    unit=row["unit"],
                    quantity=Decimal(row["quantity"]) if row["quantity"] is not None else None,
                    rate=Decimal(row["rate"]), amount=Decimal(row["amount"]),
                )
                for row in conn.execute("""
                    SELECT * FROM charge_lines
                    WHERE period = ? AND service_key = ? ORDER BY line_index
                """, (period, service_key))
            )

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
