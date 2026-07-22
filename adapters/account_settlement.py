from decimal import Decimal

import db
from core.settlement import AccountCharge, AccountPayment, settle_account


class SQLiteAccountSettlementReader:
    """Project immutable account facts into debt and credit balances."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def get(self, account_key):
        with self.connection_factory() as conn:
            charge_rows = conn.execute("""
                SELECT c.period, c.calculated, c.billed,
                       CASE WHEN cs.period IS NULL THEN 0 ELSE 1 END AS skipped
                FROM charges c
                JOIN utility_services us ON us.key = c.service_key
                LEFT JOIN charge_skips cs
                  ON cs.period = c.period AND cs.service_key = c.service_key
                WHERE us.account_key = ?
                ORDER BY c.period, c.service_key
            """, (account_key,)).fetchall()
            payment_rows = conn.execute("""
                SELECT period, amount
                FROM account_payments
                WHERE account_key = ?
                ORDER BY period, id
            """, (account_key,)).fetchall()

        grouped = {}
        for row in charge_rows:
            period = grouped.setdefault(
                row["period"], {"amount": Decimal("0"), "all_skipped": True}
            )
            skipped = bool(row["skipped"])
            period["all_skipped"] = period["all_skipped"] and skipped
            if not skipped:
                obligation = (
                    row["billed"]
                    if row["billed"] is not None
                    else row["calculated"]
                )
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
        return settle_account(charges, payments)
