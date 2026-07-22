from decimal import Decimal

import db
from core.account_ledger import BalanceAdjustmentFact, PaymentFact
from db_migrations import decimal_text


class SQLiteAccountLedger:
    """Append and reverse immutable account-level financial facts."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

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

    def reverse_payment(self, payment_id, reason):
        reason = reason.strip()
        if not reason:
            raise ValueError("Payment reversal requires a reason")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("""
                    INSERT INTO account_payment_reversals(payment_id, reason)
                    SELECT id, ? FROM account_payments payment
                    WHERE id = ? AND NOT EXISTS (
                        SELECT 1 FROM account_payment_reversals reversal
                        WHERE reversal.payment_id = payment.id
                    )
                """, (reason, payment_id))
                if cursor.rowcount != 1:
                    raise ValueError(f"Payment not found: {payment_id}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def append_adjustment(self, account_key, period, amount, reason):
        amount = Decimal(amount)
        if not amount.is_finite() or amount == 0:
            raise ValueError("Balance adjustment must be finite and non-zero")
        reason = reason.strip()
        if not reason:
            raise ValueError("Balance adjustment requires a reason")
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

    def reverse_adjustment(self, adjustment_id, reason):
        reason = reason.strip()
        if not reason:
            raise ValueError("Balance adjustment reversal requires a reason")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute("""
                    INSERT INTO account_balance_adjustment_reversals(
                        adjustment_id, reason
                    )
                    SELECT id, ? FROM account_balance_adjustments WHERE id = ?
                      AND NOT EXISTS (
                          SELECT 1
                          FROM account_balance_adjustment_reversals reversal
                          WHERE reversal.adjustment_id = account_balance_adjustments.id
                      )
                """, (reason, adjustment_id))
                if cursor.rowcount != 1:
                    raise ValueError(
                        f"Balance adjustment not found: {adjustment_id}"
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
