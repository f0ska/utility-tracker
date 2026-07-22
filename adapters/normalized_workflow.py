from decimal import Decimal

import db
from adapters.sqlite_catalog import load_utility_definition
from core.period_workflow import (
    PeriodCalculationError,
    NamedValue,
    UtilityPeriodInput,
    calculate_utility_period,
    validate_period,
)
from core.services import PaymentStatus
from db_migrations import decimal_text


class SQLiteNormalizedPeriodWorkflow:
    """Calculate and atomically persist partial normalized period updates."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def save(self, period, utilities):
        validate_period(period)
        utilities = tuple(utilities)
        self._validate_unique_inputs(utilities)
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                results = self._save_inputs(conn, period, utilities)
                conn.commit()
                return results
            except Exception:
                conn.rollback()
                raise

    def amend_period_inputs(self, period, utilities):
        """Atomically patch inputs of an existing normalized period."""
        validate_period(period)
        utilities = tuple(utilities)
        self._validate_unique_inputs(utilities)
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute(
                    "SELECT 1 FROM periods WHERE period = ?", (period,)
                ).fetchone():
                    raise PeriodCalculationError(f"Unknown period: {period}")
                results = self._save_inputs(conn, period, utilities)
                conn.commit()
                return results
            except Exception:
                conn.rollback()
                raise

    def delete_period(self, period):
        """Delete the complete mixed/custom period in one transaction."""
        validate_period(period)
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute(
                    "SELECT 1 FROM periods WHERE period = ?", (period,)
                ).fetchone():
                    raise PeriodCalculationError(f"Unknown period: {period}")
                if self._has_financial_history(conn, period):
                    raise PeriodCalculationError(
                        "Cannot delete a period with financial history"
                    )
                if self._has_later_meter_history(conn, period):
                    raise PeriodCalculationError(
                        "Cannot delete a period with later meter history"
                    )
                conn.execute("DELETE FROM periods WHERE period = ?", (period,))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def can_delete_period(self, period):
        """Return whether deleting this stored period preserves meter history."""
        validate_period(period)
        with self.connection_factory() as conn:
            exists = conn.execute(
                "SELECT 1 FROM periods WHERE period = ?", (period,)
            ).fetchone()
            return bool(
                exists
                and not self._has_financial_history(conn, period)
                and not self._has_later_meter_history(conn, period)
            )

    @staticmethod
    def _has_financial_history(conn, period):
        return conn.execute("""
            SELECT 1 FROM account_payments WHERE period = ?
            UNION ALL
            SELECT 1 FROM charge_skips WHERE period = ?
            LIMIT 1
        """, (period, period)).fetchone() is not None

    @staticmethod
    def _has_later_meter_history(conn, period):
        return conn.execute("""
            SELECT 1
            FROM meter_readings current
            JOIN meter_readings newer
              ON newer.channel_id = current.channel_id
             AND newer.period > current.period
            WHERE current.period = ? LIMIT 1
        """, (period,)).fetchone() is not None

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
        return self._persist_utility(
            conn, period, UtilityPeriodInput(service_key)
        )

    def record_payments(self, period, payments):
        self.update_charges(period, payments=payments)

    def record_billed(self, period, billed_updates):
        self.update_charges(period, billed_updates=billed_updates)

    def update_charges(self, period, billed_updates=(), payments=()):
        """Atomically update company bills and payment state for existing charges."""
        validate_period(period)
        billed_updates = tuple(billed_updates)
        payments = tuple(payments)
        _validate_unique_services(billed_updates, "Billed utilities")
        _validate_unique_services(payments, "Payment utilities")
        with self.connection_factory() as conn:
            try:
                for update in billed_updates:
                    update.validate()
                    self._update_existing_charge(
                        conn, period, update.service_key,
                        "billed = ?", (decimal_text(update.amount),),
                    )
                for payment in payments:
                    payment.validate()
                    projected_paid = self._sync_ledger_fact(conn, period, payment)
                    self._update_existing_charge(
                        conn, period, payment.service_key,
                        "paid = ?, status = ?, paid_date = ?", (
                        decimal_text(projected_paid), int(payment.status),
                        payment.paid_date,
                    ))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _sync_ledger_fact(conn, period, payment):
        service = conn.execute("""
            SELECT us.account_key
            FROM charges c
            JOIN utility_services us ON us.key = c.service_key
            WHERE c.period = ? AND c.service_key = ?
        """, (period, payment.service_key)).fetchone()
        if not service:
            raise PeriodCalculationError(
                f"Unknown utility charge: {period}/{payment.service_key}"
            )
        identity = (period, payment.service_key)
        has_payment = conn.execute("""
            SELECT 1 FROM account_payments
            WHERE source_period = ? AND source_service_key = ?
               OR (period = ? AND source_service_key = ?)
            LIMIT 1
        """, (*identity, *identity)).fetchone()
        has_skip = conn.execute("""
            SELECT 1 FROM charge_skips
            WHERE period = ? AND service_key = ?
            LIMIT 1
        """, identity).fetchone()
        if has_skip or payment.status is not PaymentStatus.PAID and has_payment:
            raise PeriodCalculationError(
                f"Financial history is immutable: {period}/{payment.service_key}"
            )
        if payment.status is PaymentStatus.PAID:
            conn.execute("""
                INSERT INTO account_payments
                    (account_key, period, amount, paid_date,
                     source_period, source_service_key)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                service["account_key"], period, decimal_text(payment.amount),
                payment.paid_date, None, payment.service_key,
            ))
            amounts = conn.execute("""
                SELECT amount FROM account_payments
                WHERE period = ? AND source_service_key = ?
            """, identity).fetchall()
            return sum(
                (Decimal(row["amount"]) for row in amounts), Decimal("0")
            )
        elif payment.status is PaymentStatus.PREPAID:
            conn.execute(
                "INSERT INTO charge_skips(period, service_key) VALUES (?, ?)",
                identity,
            )
        return payment.amount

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

    def _persist_utility(self, conn, period, period_input):
        _validate_update_values(period_input)
        existing_charge = conn.execute(
            "SELECT status FROM charges WHERE period = ? AND service_key = ?",
            (period, period_input.service_key),
        ).fetchone()
        if (
            existing_charge
            and PaymentStatus(existing_charge["status"]) is PaymentStatus.PAID
            and (period_input.readings or period_input.quantities)
        ):
            raise PeriodCalculationError(
                f"Paid utility inputs are locked: "
                f"{period}/{period_input.service_key}"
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
        defaults = self._quantity_defaults(conn, component_ids)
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
        calculation = calculate_utility_period(
            period, definition, effective_input,
            tuple(NamedValue(key, value) for key, value in previous.items()),
        )

        conn.execute("INSERT OR IGNORE INTO periods(period) VALUES (?)", (period,))
        self._write_values(conn, period, "meter_readings", "channel_id", channel_ids, period_input.readings)
        self._write_values(
            conn, period, "charge_quantities", "component_id", component_ids,
            effective_input.quantities,
        )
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
