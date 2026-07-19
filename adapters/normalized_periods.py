from decimal import Decimal

import db
from core.services import BillingMode, PaymentStatus, PeriodUtility


CAPTIONS = {
    "electricity": "Показники:",
    "gas": "Показник:",
    "gas_dist": "Обсяг:",
    "water": "Показник:",
    "garbage": "Фіксований тариф",
}


class NormalizedPeriodReader:
    """Read typed period projections from the normalized SQLite schema."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def get_utilities(self, period):
        with self.connection_factory() as conn:
            services = conn.execute("""
                SELECT s.*, c.calculated, c.billed, c.paid, c.status
                FROM utility_services s
                JOIN charges c ON c.service_key = s.key AND c.period = ?
                WHERE s.active = 1
                ORDER BY s.sort_order
            """, (period,)).fetchall()
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return tuple(self._project(conn, period, row, accounts) for row in services)

    def _project(self, conn, period, service, accounts):
        readings = conn.execute("""
            SELECT mc.key, mc.title, mc.unit, mr.value
            FROM meter_channels mc
            LEFT JOIN meter_readings mr ON mr.channel_id = mc.id AND mr.period = ?
            WHERE mc.service_key = ? AND mc.active = 1
            ORDER BY mc.sort_order
        """, (period, service["key"])).fetchall()
        quantities = conn.execute("""
            SELECT tc.key, tc.title, cq.value
            FROM tariff_components tc
            LEFT JOIN charge_quantities cq ON cq.component_id = tc.id AND cq.period = ?
            WHERE tc.service_key = ? AND tc.charge_kind = 'quantity'
            ORDER BY tc.sort_order
        """, (period, service["key"])).fetchall()

        values = []
        for reading in readings:
            if reading["value"] is None:
                continue
            label = f"{reading['title']} " if len(readings) > 1 else ""
            unit = f" {reading['unit']}" if service["key"] == "gas_dist" else ""
            values.append(f"{label}{reading['value']}{unit}")
        for quantity in quantities:
            if quantity["value"] is None:
                continue
            unit = " м³" if service["key"] == "gas_dist" else ""
            values.append(f"{quantity['value']}{unit}")

        caption = CAPTIONS.get(service["key"], "")
        description = f"{caption} {' | '.join(values)}" if values else caption
        mode = BillingMode.BILLED_ONLY if service["billing_mode"] == "billed_only" else (
            BillingMode.METERED if readings or quantities else BillingMode.FIXED
        )
        return PeriodUtility(
            key=service["key"],
            title=service["title"],
            description=description,
            account_number=accounts.get(
                "gas" if service["key"] == "gas_dist" else service["key"], ""
            ),
            calculated=_money(service["calculated"]),
            billed=_money(service["billed"]),
            paid=_money(service["paid"]) or Decimal("0"),
            payment_status=PaymentStatus(service["status"]),
            billing_mode=mode,
        )


def _money(value):
    return Decimal(value) if value is not None else None
