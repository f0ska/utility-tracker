from datetime import date
from decimal import Decimal

import db
from adapters.metering_provenance import read_episode
from adapters.sqlite_metering import SQLiteMetering
from core.period_editor import PeriodEditor, PeriodField, UtilityPeriodEditor
from core.period_workflow import validate_period
from core.services import BillingMode


class SQLitePeriodEditor:
    """Build a framework-neutral, catalog-driven period entry projection."""

    def __init__(self, connection_factory=db.get_connection, clock=date.today):
        self.connection_factory = connection_factory
        self.clock = clock
        self.metering = SQLiteMetering(connection_factory)

    def load(self, period):
        validate_period(period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            context = self.metering.period_context(conn, period, self.clock)
            services = conn.execute("""
                SELECT * FROM utility_services
                WHERE active = 1 ORDER BY sort_order, key
            """).fetchall()
            saved = conn.execute('SELECT 1 FROM periods WHERE period=?', (period,)).fetchone()
            archived = frozenset() if saved else self.metering.archived_period_services(conn, period)
            utilities = tuple(self._utility(conn, period, row) for row in services if row['key'] not in archived)
        return PeriodEditor(period, period, utilities, expected_metering_context=context)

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
            "SELECT billed FROM charges "
            "WHERE period = ? AND service_key = ?",
            (period, service["key"]),
        ).fetchone()
        exists_in_period = bool(
            charge
            or any(row["current_value"] is not None for row in channels)
            or any(row["current_value"] is not None for row in components)
        )
        activation = next((row for row in SQLiteMetering.applicable(conn, period) if row['service_key'] == service['key']), None)
        episode_accounting = activation is not None
        saved = read_episode(conn, period, service['key']) if charge else None
        if activation and not charge:
            snapshot = SQLiteMetering._load(conn, activation['stream_id'])
            if SQLiteMetering.month_end(snapshot, period) is None:
                channels = []
        if saved is not None:
            keys = {r.channel_key for r in saved.submission_readings}
            channels = [row for row in channels if row['key'] in keys]
        readings = tuple(PeriodField(
            row["key"], row["title"], row["unit"],
            next((r.value for r in saved.submission_readings if r.channel_key == row["key"]), None) if saved is not None else _decimal(row["current_value"]),
            required=True,
            editable=not exists_in_period and not bool(row["has_later"]),
            lock_reason=(
                "Архівні показники незмінні" if exists_in_period
                else "Існують пізніші показники" if row["has_later"]
                else None
            ),
        ) for row in channels)
        quantities = tuple(PeriodField(
            row["key"], row["title"], row["unit"],
            _decimal(row["current_value"]), _decimal(row["default_value"]),
            required=True, editable=not exists_in_period,
            lock_reason="Архівні показники незмінні" if exists_in_period else None,
        ) for row in components)
        mode = BillingMode(service["catalog_mode"])
        can_edit = any(
            field.editable for field in readings + quantities
        )
        return UtilityPeriodEditor(
            service_key=service["key"], title=service["title"], billing_mode=mode,
            readings=readings, quantities=quantities,
            billed=_decimal(charge["billed"]) if charge else None,
            billed_editable=mode is BillingMode.BILLED_ONLY,
            can_edit=can_edit,
            exists_in_period=exists_in_period,
            episode_accounting=episode_accounting,
        )


def _decimal(value):
    return Decimal(value) if value is not None else None
