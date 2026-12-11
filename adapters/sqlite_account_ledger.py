from decimal import Decimal
from sqlite3 import Connection

from adapters.metering_provenance import read_episode
from core.settlement import (
    AccountAdjustment,
    AccountCharge,
    AccountPayment,
    AccountSettlement,
    settle_account,
)


def read_source_account_ledger(conn: Connection, account_key: str) -> AccountSettlement:
    """Project source financial facts using the caller’s connection."""
    charge_rows = conn.execute("""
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
        ORDER BY charge.period, charge.service_key
    """, (account_key,)).fetchall()
    payment_rows = conn.execute("""
        SELECT payment.period, payment.amount
        FROM account_payments payment
        LEFT JOIN account_payment_reversals reversal
          ON reversal.payment_id = payment.id
        WHERE payment.account_key = ?
          AND reversal.payment_id IS NULL
          ORDER BY payment.period, payment.id
    """, (account_key,)).fetchall()
    adjustment_rows = conn.execute("""
        SELECT adjustment.period, adjustment.amount
        FROM account_balance_adjustments adjustment
        LEFT JOIN account_balance_adjustment_reversals reversal
          ON reversal.adjustment_id = adjustment.id
        WHERE adjustment.account_key = ?
          AND reversal.adjustment_id IS NULL
          ORDER BY adjustment.period, adjustment.id
    """, (account_key,)).fetchall()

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
