from decimal import Decimal

import db
from adapters.metering_provenance import read_episode
from core.catalog import ChargeKind
from core.period_workflow import (
    CalculationDetailsStatus,
    ChargeLineSnapshot,
    MeterReadingSnapshot,
    UtilityBillDetails,
    validate_period,
)
from core.services import BillingMode, PeriodUtility


class NormalizedPeriodReader:
    """Read typed period projections from the normalized SQLite schema."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def get_utility_details(self, period, service_key):
        validate_period(period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            service = conn.execute("""
                SELECT s.*, c.calculated, c.billed
                FROM utility_services s
                JOIN charges c ON c.service_key = s.key AND c.period = ?
                WHERE s.key = ?
            """, (period, service_key)).fetchone()
            if not service:
                return None
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return self._details(conn, period, service, accounts)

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
        provenance = read_episode(conn, period, service_key)
        if provenance is not None:
            readings = provenance.submission_readings
            active_channel_keys = tuple(r.channel_key for r in readings)
        lines = tuple(
            ChargeLineSnapshot(
                component_key=row["component_key"], title=row["title"],
                kind=ChargeKind(row["charge_kind"]), unit=row["unit"],
                quantity=_money(row["quantity"]), rate=Decimal(row["rate"]),
                amount=Decimal(row["amount"]),
                interval_start=row["interval_start"], interval_end=row["interval_end"],
            )
            for row in conn.execute("""
                SELECT * FROM charge_lines
                WHERE period = ? AND service_key = ? ORDER BY line_index
            """, (period, service_key))
        )
        mode = BillingMode(service["catalog_mode"])
        if lines:
            details_status = CalculationDetailsStatus.SNAPSHOT
        elif service["billing_mode"] == "billed_only":
            # Legacy provider-billed charges remain presentation-compatible
            # after the catalog gains a fixed-rate calculation mode.
            details_status = CalculationDetailsStatus.NOT_APPLICABLE
        else:
            details_status = CalculationDetailsStatus.UNAVAILABLE_LEGACY
        return UtilityBillDetails(
            period=period, service_key=service_key, title=service["title"],
            account_number=accounts.get(service["account_key"], ""),
            billing_mode=mode, readings=readings, lines=lines,
            calculation_details=details_status,
            calculated=_money(service["calculated"]),
            billed=_money(service["billed"]),
            active_channel_keys=active_channel_keys,
            account_key=service["account_key"],
            reading_account_number=accounts.get(
                service["reading_account_key"], ""
            ),
            reading_account_key=service["reading_account_key"],
            episode_provenance=provenance,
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

        provenance = read_episode(conn, period, service['key'])
        if provenance is not None:
            values = [f"{q.value} {next(c.unit for c in provenance.stream.channels if c.channel_id == q.key)}" for q in provenance.channel_quantities]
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
            billing_mode=mode,
            reading_account_number=accounts.get(
                service["reading_account_key"], ""
            ),
            reading_account_key=service["reading_account_key"],
        )


def _money(value):
    return Decimal(value) if value is not None else None


def previous_readings(conn, period, channel_ids):
    values = {}
    for key, channel_id in channel_ids.items():
        row = conn.execute("""
            SELECT value FROM meter_readings
            WHERE channel_id = ? AND period < ?
            ORDER BY period DESC LIMIT 1
        """, (channel_id, period)).fetchone()
        values[key] = Decimal(row["value"]) if row else None
    return values
