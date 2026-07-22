from decimal import Decimal

import db
from core.settlement import (
    AccountCharge,
    AccountAdjustment,
    AccountPayment,
    SettlementStatus,
    settle_account,
)


class SQLiteAccountSettlementReader:
    """Project immutable account facts into debt and credit balances."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def get(self, account_key):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            return self._read(conn, account_key)

    def has_outstanding_before(self, period):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            account_keys = tuple(row["account_key"] for row in conn.execute("""
                SELECT DISTINCT us.account_key
                FROM charges c
                JOIN utility_services us ON us.key = c.service_key
                WHERE c.period < ?
            """, (period,)))
            return any(
                any(item.status is SettlementStatus.OUTSTANDING
                    for item in self._read(
                        conn, account_key,
                        charge_before=period, payment_through=period,
                    ).periods)
                for account_key in account_keys
            )

    @staticmethod
    def _read(
        conn, account_key, charge_before=None, payment_through=None,
    ):
        charge_period_filter = "AND c.period < ?" if charge_before else ""
        charge_parameters = (
            (account_key, charge_before) if charge_before else (account_key,)
        )
        payment_period_filter = "AND period <= ?" if payment_through else ""
        payment_parameters = (
            (account_key, payment_through) if payment_through else (account_key,)
        )
        charge_rows = conn.execute(f"""
                SELECT c.period, c.calculated, c.billed, us.obligation_basis,
                       EXISTS(
                           SELECT 1
                           FROM meter_readings previous
                           JOIN meter_channels channel
                             ON channel.id = previous.channel_id
                           WHERE channel.service_key = c.service_key
                             AND previous.period < c.period
                       ) AS has_previous_reading,
                       CASE WHEN cs.period IS NULL OR csr.period IS NOT NULL
                            THEN 0 ELSE 1 END AS skipped
                FROM charges c
                JOIN utility_services us ON us.key = c.service_key
                LEFT JOIN charge_skips cs
                  ON cs.period = c.period AND cs.service_key = c.service_key
                LEFT JOIN charge_skip_reversals csr
                  ON csr.period = cs.period AND csr.service_key = cs.service_key
                WHERE us.account_key = ?
                {charge_period_filter}
                ORDER BY c.period, c.service_key
            """, charge_parameters).fetchall()
        payment_rows = conn.execute(f"""
                SELECT period, amount
                FROM account_payments payment
                LEFT JOIN account_payment_reversals reversal
                  ON reversal.payment_id = payment.id
                WHERE account_key = ?
                  AND reversal.payment_id IS NULL
                {payment_period_filter}
                ORDER BY period, payment.id
            """, payment_parameters).fetchall()
        adjustment_rows = conn.execute(f"""
                SELECT period, amount
                FROM account_balance_adjustments adjustment
                LEFT JOIN account_balance_adjustment_reversals reversal
                  ON reversal.adjustment_id = adjustment.id
                WHERE account_key = ?
                  AND reversal.adjustment_id IS NULL
                {payment_period_filter}
                ORDER BY period, adjustment.id
            """, payment_parameters).fetchall()

        grouped = {}
        for row in charge_rows:
            period = grouped.setdefault(
                row["period"], {"amount": Decimal("0"), "all_skipped": True}
            )
            skipped = bool(row["skipped"])
            period["all_skipped"] = period["all_skipped"] and skipped
            if not skipped:
                preferred = row[row["obligation_basis"]]
                if (
                    row["obligation_basis"] == "calculated"
                    and preferred is not None
                    and Decimal(preferred) == 0
                    and not row["has_previous_reading"]
                ):
                    preferred = None
                fallback = (
                    row["billed"]
                    if row["obligation_basis"] == "calculated"
                    else row["calculated"]
                )
                obligation = preferred if preferred is not None else fallback
                if obligation is not None:
                    period["amount"] += Decimal(obligation)

        charges = tuple(
            AccountCharge(period, values["amount"], values["all_skipped"])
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
