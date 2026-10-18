from datetime import date
from decimal import Decimal, InvalidOperation

import db
from adapters.metering_provenance import read_episode
from core.account_ledger import BalanceAdjustmentFact, PaymentFact
from core.settlement import (
    AccountAdjustment,
    AccountCharge,
    AccountPayment,
    SettlementStatus,
    settle_account,
)
from db_migrations import decimal_text


class SQLiteAccountLedger:
    """Append and reverse immutable account-level financial facts."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def append_payment(self, period, service_key, amount, paid_date):
        try:
            amount = Decimal(amount)
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError(
                "Payment amount must be finite and non-negative"
            ) from error
        if not amount.is_finite() or amount < 0:
            raise ValueError("Payment amount must be finite and non-negative")
        try:
            date.fromisoformat(paid_date)
        except (TypeError, ValueError) as error:
            raise ValueError("Payment date must use YYYY-MM-DD") from error
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                service = conn.execute("""
                    SELECT utility.account_key
                    FROM charges charge
                    JOIN utility_services utility
                      ON utility.key = charge.service_key
                    WHERE charge.period = ? AND charge.service_key = ?
                """, (period, service_key)).fetchone()
                if service is None:
                    raise ValueError(
                        f"Unknown utility charge: {period}/{service_key}"
                    )
                if conn.execute("""
                    SELECT 1
                    FROM charge_skips skip
                    LEFT JOIN charge_skip_reversals reversal
                      ON reversal.skip_id = skip.id
                    WHERE skip.period = ? AND skip.service_key = ?
                      AND reversal.skip_id IS NULL
                """, (period, service_key)).fetchone():
                    raise ValueError(
                        f"Skipped utility charge: {period}/{service_key}"
                    )
                conn.execute("""
                    INSERT INTO account_payments(
                        account_key, period, amount, paid_date,
                        source_period, source_service_key
                    ) VALUES (?, ?, ?, ?, NULL, ?)
                """, (
                    service["account_key"], period, decimal_text(amount),
                    paid_date, service_key,
                ))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get(self, account_key):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            return self._read(conn, account_key)

    def has_outstanding_before(self, period):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            account_keys = tuple(
                row["account_key"] for row in conn.execute("""
                    SELECT DISTINCT utility.account_key
                    FROM charges charge
                    JOIN utility_services utility
                      ON utility.key = charge.service_key
                    WHERE charge.period < ?
                """, (period,))
            )
            return any(
                any(item.status is SettlementStatus.OUTSTANDING
                    for item in self._read(
                        conn, account_key,
                        charge_before=period,
                        payment_through=period,
                    ).periods)
                for account_key in account_keys
            )

    @staticmethod
    def _read(
        conn, account_key, charge_before=None, payment_through=None,
    ):
        charge_period_filter = "AND charge.period < ?" if charge_before else ""
        charge_parameters = (
            (account_key, charge_before) if charge_before else (account_key,)
        )
        payment_period_filter = (
            "AND payment.period <= ?" if payment_through else ""
        )
        payment_parameters = (
            (account_key, payment_through)
            if payment_through else (account_key,)
        )
        adjustment_period_filter = (
            "AND adjustment.period <= ?" if payment_through else ""
        )
        adjustment_parameters = (
            (account_key, payment_through)
            if payment_through else (account_key,)
        )
        charge_rows = conn.execute(f"""
            SELECT charge.period, charge.service_key, charge.calculated, charge.billed,
                   utility.obligation_basis,
                   EXISTS(
                       SELECT 1
                       FROM meter_readings previous
                       JOIN meter_channels channel
                         ON channel.id = previous.channel_id
                       WHERE channel.service_key = charge.service_key
                         AND previous.period < charge.period
                   ) AS has_previous_reading,
                   EXISTS(
                       SELECT 1
                       FROM charge_skips skip
                       LEFT JOIN charge_skip_reversals skip_reversal
                         ON skip_reversal.skip_id = skip.id
                       WHERE skip.period = charge.period
                         AND skip.service_key = charge.service_key
                         AND skip_reversal.skip_id IS NULL
                   ) AS skipped
            FROM charges charge
            JOIN utility_services utility
              ON utility.key = charge.service_key
            WHERE utility.account_key = ?
            {charge_period_filter}
            ORDER BY charge.period, charge.service_key
        """, charge_parameters).fetchall()
        payment_rows = conn.execute(f"""
            SELECT payment.period, payment.amount
            FROM account_payments payment
            LEFT JOIN account_payment_reversals reversal
              ON reversal.payment_id = payment.id
            WHERE payment.account_key = ?
              AND reversal.payment_id IS NULL
              {payment_period_filter}
            ORDER BY payment.period, payment.id
        """, payment_parameters).fetchall()
        adjustment_rows = conn.execute(f"""
            SELECT adjustment.period, adjustment.amount
            FROM account_balance_adjustments adjustment
            LEFT JOIN account_balance_adjustment_reversals reversal
              ON reversal.adjustment_id = adjustment.id
            WHERE adjustment.account_key = ?
              AND reversal.adjustment_id IS NULL
              {adjustment_period_filter}
            ORDER BY adjustment.period, adjustment.id
        """, adjustment_parameters).fetchall()

        grouped = {}
        for row in charge_rows:
            period = grouped.setdefault(
                row["period"], {
                    "amount": Decimal("0"),
                    "all_skipped": True,
                    "obligation_totals": {Decimal("0")},
                }
            )
            skipped = bool(row["skipped"])
            period["all_skipped"] = period["all_skipped"] and skipped
            if skipped:
                continue
            calculated = row["calculated"]
            if (
                calculated is not None
                and Decimal(calculated) == 0
                and not row["has_previous_reading"]
                and read_episode(conn, row["period"], row["service_key"]) is None
            ):
                calculated = None
            preferred = (
                calculated
                if row["obligation_basis"] == "calculated"
                else row["billed"]
            )
            alternate = (
                row["billed"]
                if row["obligation_basis"] == "calculated"
                else calculated
            )
            obligation = preferred if preferred is not None else alternate
            if obligation is not None:
                period["amount"] += Decimal(obligation)
            available = (
                {Decimal(value) for value in (preferred, alternate)
                 if value is not None}
                or {Decimal("0")}
            )
            period["obligation_totals"] = {
                total + amount
                for total in period["obligation_totals"]
                for amount in available
            }

        charges = tuple(
            AccountCharge(
                period,
                values["amount"],
                values["all_skipped"],
                tuple(sorted(
                    values["obligation_totals"] - {values["amount"]}
                )),
            )
            for period, values in grouped.items()
        )
        payments = tuple(
            AccountPayment(row["period"], Decimal(row["amount"]))
            for row in payment_rows
        )
        adjustments = tuple(
            AccountAdjustment(row["period"], Decimal(row["amount"]))
            for row in adjustment_rows
        )
        return settle_account(charges, payments, adjustments)

    def append_skip(self, period, service_key):
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute("""
                    SELECT 1 FROM charges
                    WHERE period = ? AND service_key = ?
                """, (period, service_key)).fetchone():
                    raise ValueError(
                        f"Unknown utility charge: {period}/{service_key}"
                    )
                if conn.execute("""
                    SELECT 1
                    FROM account_payments payment
                    LEFT JOIN account_payment_reversals reversal
                      ON reversal.payment_id = payment.id
                    WHERE payment.period = ?
                      AND payment.source_service_key = ?
                      AND reversal.payment_id IS NULL
                """, (period, service_key)).fetchone():
                    raise ValueError(
                        f"Paid utility charge: {period}/{service_key}"
                    )
                if conn.execute("""
                    SELECT 1
                    FROM charge_skips skip
                    LEFT JOIN charge_skip_reversals reversal
                      ON reversal.skip_id = skip.id
                    WHERE skip.period = ? AND skip.service_key = ?
                      AND reversal.skip_id IS NULL
                """, (period, service_key)).fetchone():
                    raise ValueError(
                        f"Already skipped: {period}/{service_key}"
                    )
                conn.execute("""
                    INSERT INTO charge_skips(period, service_key)
                    VALUES (?, ?)
                """, (period, service_key))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def reverse_skip(self, period, service_key, reason):
        reason = _required_reason(reason, "Skip reversal requires a reason")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("""
                    INSERT INTO charge_skip_reversals(
                        skip_id, reason
                    )
                    SELECT skip.id, ?
                    FROM charge_skips skip
                    LEFT JOIN charge_skip_reversals reversal
                      ON reversal.skip_id = skip.id
                    WHERE skip.period = ? AND skip.service_key = ?
                      AND reversal.skip_id IS NULL
                    ORDER BY skip.id DESC
                    LIMIT 1
                """, (reason, period, service_key))
                if cursor.rowcount != 1:
                    raise ValueError(
                        f"Active skip not found: {period}/{service_key}"
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def list_payments(self, period, service_key):
        with self.connection_factory() as conn:
            return tuple(PaymentFact(
                row["id"], row["period"], row["source_service_key"],
                Decimal(row["amount"]), row["paid_date"],
            ) for row in conn.execute("""
                SELECT payment.* FROM account_payments payment
                LEFT JOIN account_payment_reversals reversal
                  ON reversal.payment_id = payment.id
                WHERE payment.period = ?
                  AND payment.source_service_key = ?
                  AND reversal.payment_id IS NULL
                ORDER BY payment.id
            """, (period, service_key)))

    def reverse_payment(self, period, service_key, payment_id, reason):
        reason = _required_reason(
            reason, "Payment reversal requires a reason"
        )
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("""
                    INSERT INTO account_payment_reversals(payment_id, reason)
                    SELECT id, ? FROM account_payments payment
                    WHERE id = ?
                      AND payment.period = ?
                      AND payment.source_service_key = ?
                      AND NOT EXISTS (
                        SELECT 1 FROM account_payment_reversals reversal
                        WHERE reversal.payment_id = payment.id
                    )
                """, (reason, payment_id, period, service_key))
                if cursor.rowcount != 1:
                    raise ValueError(f"Payment not found: {payment_id}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def append_adjustment(self, account_key, period, amount, reason):
        try:
            amount = Decimal(amount)
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError(
                "Balance adjustment must be finite and non-zero"
            ) from error
        if not amount.is_finite() or amount == 0:
            raise ValueError("Balance adjustment must be finite and non-zero")
        reason = _required_reason(
            reason, "Balance adjustment requires a reason"
        )
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute(
                    "SELECT 1 FROM periods WHERE period = ?", (period,)
                ).fetchone():
                    raise ValueError(f"Unknown period: {period}")
                if not conn.execute("""
                    SELECT 1 FROM utility_services
                    WHERE account_key = ? AND active = 1
                """, (account_key,)).fetchone():
                    raise ValueError(f"Unknown active account: {account_key}")
                conn.execute("""
                    INSERT INTO account_balance_adjustments(
                        account_key, period, amount, reason
                    ) VALUES (?, ?, ?, ?)
                """, (account_key, period, decimal_text(amount), reason))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def list_adjustments(self, account_key):
        with self.connection_factory() as conn:
            return tuple(BalanceAdjustmentFact(
                row["id"], row["period"], Decimal(row["amount"]), row["reason"],
            ) for row in conn.execute("""
                SELECT adjustment.*
                FROM account_balance_adjustments adjustment
                LEFT JOIN account_balance_adjustment_reversals reversal
                  ON reversal.adjustment_id = adjustment.id
                WHERE adjustment.account_key = ?
                  AND reversal.adjustment_id IS NULL
                ORDER BY adjustment.period, adjustment.id
            """, (account_key,)))

    def reverse_adjustment(self, account_key, adjustment_id, reason):
        reason = _required_reason(
            reason, "Balance adjustment reversal requires a reason"
        )
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("""
                    INSERT INTO account_balance_adjustment_reversals(
                        adjustment_id, reason
                    )
                    SELECT id, ? FROM account_balance_adjustments
                    WHERE id = ? AND account_key = ?
                      AND NOT EXISTS (
                          SELECT 1
                          FROM account_balance_adjustment_reversals reversal
                          WHERE reversal.adjustment_id = account_balance_adjustments.id
                      )
                """, (reason, adjustment_id, account_key))
                if cursor.rowcount != 1:
                    raise ValueError(
                        f"Balance adjustment not found: {adjustment_id}"
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise


def _required_reason(value, message):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)
    return value.strip()
