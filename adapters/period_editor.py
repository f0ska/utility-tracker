from decimal import Decimal

import db
from core.catalog import ChargeKind
from core.period_editor import PeriodEditor, PeriodField, UtilityPeriodEditor
from core.period_workflow import validate_period
from core.services import BillingMode, PaymentStatus


class SQLitePeriodEditor:
    """Build a framework-neutral, catalog-driven period entry projection."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def load(self, period):
        validate_period(period)
        with self.connection_factory() as conn:
            services = conn.execute("""
                SELECT * FROM utility_services
                WHERE active = 1 ORDER BY sort_order, key
            """).fetchall()
            utilities = tuple(self._utility(conn, period, row) for row in services)
        return PeriodEditor(period, period, utilities)

    @staticmethod
    def _utility(conn, period, service):
        channels = conn.execute("""
            SELECT mc.*,
                   (SELECT mr.value FROM meter_readings mr
                    WHERE mr.period = ? AND mr.channel_id = mc.id) AS current_value,
                   EXISTS(SELECT 1 FROM meter_readings later
                          WHERE later.channel_id = mc.id AND later.period > ?) AS has_later
            FROM meter_channels mc
            WHERE mc.service_key = ? AND mc.active = 1
            ORDER BY mc.sort_order, mc.key
        """, (period, period, service["key"])).fetchall()
        components = conn.execute("""
            SELECT tc.*, cq.value AS current_value, qd.value AS default_value
            FROM tariff_components tc
            LEFT JOIN charge_quantities cq
              ON cq.component_id = tc.id AND cq.period = ?
            LEFT JOIN quantity_defaults qd ON qd.component_id = tc.id
            WHERE tc.service_key = ? AND tc.active = 1
              AND tc.charge_kind = 'quantity'
            ORDER BY tc.sort_order, tc.key
        """, (period, service["key"])).fetchall()
        charge = conn.execute(
            "SELECT billed, status FROM charges "
            "WHERE period = ? AND service_key = ?",
            (period, service["key"]),
        ).fetchone()
        is_paid = bool(
            charge and PaymentStatus(charge["status"]) is PaymentStatus.PAID
        )
        readings = tuple(PeriodField(
            row["key"], row["title"], row["unit"], _decimal(row["current_value"]),
            required=True,
            editable=not is_paid and not bool(row["has_later"]),
            lock_reason=(
                "Послугу вже оплачено" if is_paid
                else "Існують пізніші показники" if row["has_later"]
                else None
            ),
        ) for row in channels)
        quantities = tuple(PeriodField(
            row["key"], row["title"], row["unit"],
            _decimal(row["current_value"]), _decimal(row["default_value"]),
            required=True, editable=not is_paid,
            lock_reason="Послугу вже оплачено" if is_paid else None,
        ) for row in components)
        mode = BillingMode(service["catalog_mode"])
        exists_in_period = bool(
            charge
            or any(field.value is not None for field in readings)
            or any(field.value is not None for field in quantities)
        )
        can_edit = any(
            field.editable for field in readings + quantities
        )
        can_delete = exists_in_period and not any(
            bool(row["has_later"]) for row in channels
        )
        return UtilityPeriodEditor(
            service_key=service["key"], title=service["title"], billing_mode=mode,
            readings=readings, quantities=quantities,
            billed=_decimal(charge["billed"]) if charge else None,
            billed_editable=mode is BillingMode.BILLED_ONLY,
            can_edit=can_edit, can_delete=can_delete,
            exists_in_period=exists_in_period,
        )


def _decimal(value):
    return Decimal(value) if value is not None else None
