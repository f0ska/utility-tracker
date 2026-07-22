from decimal import Decimal
from datetime import datetime

import db
from core.catalog import ChargeKind
from core.period_workflow import (
    CalculationDetailsStatus,
    ChargeLineSnapshot,
    MeterReadingSnapshot,
    PeriodBillDetails,
    UtilityBillDetails,
    validate_period,
)
from core.services import BillingMode, PaymentStatus, PeriodUtility
from core.reminders import Reminder, ReminderKind


class NormalizedPeriodReader:
    """Read typed period projections from the normalized SQLite schema."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def get_utilities(self, period):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            services = conn.execute("""
                SELECT s.*, c.calculated, c.billed, c.paid, c.status
                FROM utility_services s
                JOIN charges c ON c.service_key = s.key AND c.period = ?
                ORDER BY s.sort_order
            """, (period,)).fetchall()
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return tuple(self._project(conn, period, row, accounts) for row in services)

    def get_utility_details(self, period, service_key):
        validate_period(period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            service = conn.execute("""
                SELECT s.*, c.calculated, c.billed, c.paid, c.status, c.paid_date
                FROM utility_services s
                JOIN charges c ON c.service_key = s.key AND c.period = ?
                WHERE s.key = ?
            """, (period, service_key)).fetchone()
            if not service:
                return None
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return self._details(conn, period, service, accounts)

    def get_period_details(self, period):
        validate_period(period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return self._period_details(conn, period, accounts)

    def list_period_details(self, start_period=None, end_period=None):
        """Return all periods newest-first from the normalized model."""
        if (start_period is None) != (end_period is None):
            raise ValueError("Both period range bounds are required")
        if start_period is not None:
            validate_period(start_period)
            validate_period(end_period)
            if start_period > end_period:
                raise ValueError("Start period cannot be later than end period")
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            if start_period is None:
                period_rows = conn.execute(
                    "SELECT period FROM periods ORDER BY period DESC"
                )
            else:
                period_rows = conn.execute("""
                    SELECT period FROM periods
                    WHERE period BETWEEN ? AND ? ORDER BY period DESC
                """, (start_period, end_period))
            periods = [row["period"] for row in period_rows]
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return tuple(
                details
                for period in periods
                if (details := self._period_details(conn, period, accounts)) is not None
            )

    def list_periods(self):
        """Return periods with charges, newest first."""
        with self.connection_factory() as conn:
            return tuple(row["period"] for row in conn.execute("""
                SELECT DISTINCT p.period
                FROM periods p
                JOIN charges c ON c.period = p.period
                ORDER BY p.period DESC
            """))

    def get_reminders(self, now=None):
        """Build reminder projections from active meters and normalized charges."""
        now = now or datetime.now()
        previous_year = now.year if now.month > 1 else now.year - 1
        previous_month = now.month - 1 if now.month > 1 else 12
        previous_period = f"{previous_year:04d}-{previous_month:02d}"
        current_period = f"{now.year:04d}-{now.month:02d}"

        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            missing_titles = [row["title"] for row in conn.execute("""
                SELECT s.title
                FROM utility_services s
                JOIN meter_channels mc
                  ON mc.service_key = s.key AND mc.active = 1
                LEFT JOIN meter_readings mr
                  ON mr.channel_id = mc.id AND mr.period = ?
                WHERE s.active = 1
                GROUP BY s.key, s.title, s.sort_order
                HAVING COUNT(mr.channel_id) < COUNT(mc.id)
                ORDER BY s.sort_order
            """, (previous_period,))]
            has_unpaid = conn.execute("""
                SELECT 1 FROM charges
                WHERE period < ? AND status = ?
                LIMIT 1
            """, (current_period, int(PaymentStatus.UNPAID))).fetchone() is not None

        reminders = []
        if missing_titles:
            reminders.append(Reminder(
                kind=ReminderKind.READINGS_MISSING,
                title="Необхідно подати показники!",
                message=(
                    f"Не введено показники за попередній період "
                    f"({previous_period}) для: {', '.join(missing_titles)}."
                ),
            ))
        if now.day >= 15 and has_unpaid:
            reminders.append(Reminder(
                kind=ReminderKind.PAYMENT_DUE,
                title="Наближається термін оплати (до 20 числа)!",
                message="У вас є неоплачені комунальні послуги за попередні періоди.",
            ))
        return tuple(reminders)

    def _period_details(self, conn, period, accounts):
        services = conn.execute("""
            SELECT s.*, c.calculated, c.billed, c.paid, c.status, c.paid_date
            FROM utility_services s
            JOIN charges c ON c.service_key = s.key AND c.period = ?
            ORDER BY s.sort_order
        """, (period,)).fetchall()
        if not services:
            return None
        utilities = tuple(
            self._details(conn, period, service, accounts) for service in services
        )
        billed_values = [
            utility.billed for utility in utilities if utility.billed is not None
        ]
        return PeriodBillDetails(
            period=period,
            utilities=utilities,
            calculated_total=sum(
                (utility.calculated or Decimal("0") for utility in utilities),
                Decimal("0"),
            ),
            billed_total=sum(billed_values, Decimal("0")) if billed_values else None,
            paid_total=sum((utility.paid for utility in utilities), Decimal("0")),
        )

    def _details(self, conn, period, service, accounts):
        service_key = service["key"]
        active_channel_keys = tuple(
            row["key"] for row in conn.execute("""
                SELECT key FROM meter_channels
                WHERE service_key = ? AND active = 1
                ORDER BY sort_order
            """, (service_key,))
        )
        readings = tuple(
            MeterReadingSnapshot(
                channel_key=row["key"], title=row["title"], unit=row["unit"],
                value=Decimal(row["value"]),
                previous=_money(row["previous_value"]),
            )
            for row in conn.execute("""
                SELECT mc.key, mc.title, mc.unit, mr.value,
                       (SELECT previous.value FROM meter_readings previous
                        WHERE previous.channel_id = mr.channel_id
                          AND previous.period < mr.period
                        ORDER BY previous.period DESC LIMIT 1) AS previous_value
                FROM meter_readings mr
                JOIN meter_channels mc ON mc.id = mr.channel_id
                WHERE mr.period = ? AND mc.service_key = ?
                ORDER BY mc.sort_order
            """, (period, service_key))
        )
        lines = tuple(
            ChargeLineSnapshot(
                component_key=row["component_key"], title=row["title"],
                kind=ChargeKind(row["charge_kind"]), unit=row["unit"],
                quantity=_money(row["quantity"]), rate=Decimal(row["rate"]),
                amount=Decimal(row["amount"]),
            )
            for row in conn.execute("""
                SELECT * FROM charge_lines
                WHERE period = ? AND service_key = ? ORDER BY line_index
            """, (period, service_key))
        )
        mode = BillingMode(service["catalog_mode"])
        if mode is BillingMode.BILLED_ONLY:
            details_status = CalculationDetailsStatus.NOT_APPLICABLE
        elif lines:
            details_status = CalculationDetailsStatus.SNAPSHOT
        else:
            details_status = CalculationDetailsStatus.UNAVAILABLE_LEGACY
        return UtilityBillDetails(
            period=period, service_key=service_key, title=service["title"],
            account_number=accounts.get(service["account_key"], ""),
            billing_mode=mode, readings=readings, lines=lines,
            calculation_details=details_status,
            calculated=_money(service["calculated"]),
            billed=_money(service["billed"]),
            paid=_money(service["paid"]) or Decimal("0"),
            payment_status=PaymentStatus(service["status"]),
            paid_date=service["paid_date"],
            active_channel_keys=active_channel_keys,
            account_key=service["account_key"],
        )

    def _project(self, conn, period, service, accounts):
        readings = conn.execute("""
            SELECT mc.key, mc.title, mc.unit, mc.show_unit, mr.value
            FROM meter_channels mc
            LEFT JOIN meter_readings mr ON mr.channel_id = mc.id AND mr.period = ?
            WHERE mc.service_key = ? AND mc.active = 1
            ORDER BY mc.sort_order
        """, (period, service["key"])).fetchall()
        quantities = conn.execute("""
            SELECT tc.key, tc.title, tc.unit, cq.value
            FROM tariff_components tc
            LEFT JOIN charge_quantities cq ON cq.component_id = tc.id AND cq.period = ?
            WHERE tc.service_key = ? AND tc.charge_kind = 'quantity' AND tc.active = 1
            ORDER BY tc.sort_order
        """, (period, service["key"])).fetchall()

        values = []
        for reading in readings:
            if reading["value"] is None:
                continue
            label = f"{reading['title']} " if len(readings) > 1 else ""
            unit = f" {reading['unit']}" if reading["show_unit"] else ""
            values.append(f"{label}{reading['value']}{unit}")
        for quantity in quantities:
            if quantity["value"] is None:
                continue
            unit = f" {quantity['unit']}" if quantity["unit"] else ""
            values.append(f"{quantity['value']}{unit}")

        caption = service["reading_caption"]
        description = " ".join(part for part in (caption, " | ".join(values)) if part) if values else service["empty_description"]
        mode = BillingMode(service["catalog_mode"])
        return PeriodUtility(
            key=service["key"],
            title=service["title"],
            description=description,
            account_number=accounts.get(service["account_key"], ""),
            account_key=service["account_key"],
            calculated=_money(service["calculated"]),
            billed=_money(service["billed"]),
            paid=_money(service["paid"]) or Decimal("0"),
            payment_status=PaymentStatus(service["status"]),
            billing_mode=mode,
        )


def _money(value):
    return Decimal(value) if value is not None else None
