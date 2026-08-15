from decimal import Decimal

import db
from core.tariff_dates import normalize_effective_date
from core.tariff_settings import TariffSetting, TariffSettingKind
from core.tariff_workflow import TariffMonthSnapshot


class SQLiteTariffSettingsReader:
    """Project all active rate and quantity-default settings for the UI."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def list(self, effective_date):
        effective_date = normalize_effective_date(effective_date)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            components = conn.execute("""
                SELECT s.key AS service_key, s.title AS service_title, s.account_key,
                       tc.key AS component_key, tc.title AS component_title,
                       tc.charge_kind,
                       COALESCE(NULLIF(tc.unit, ''), mc.unit, '') AS unit,
                       (SELECT tr.value FROM tariff_rates tr
                        WHERE tr.component_id = tc.id AND tr.effective_from <= ?
                        ORDER BY tr.effective_from DESC LIMIT 1) AS rate,
                       qd.value AS default_value
                FROM utility_services s
                JOIN tariff_components tc
                  ON tc.service_key = s.key AND tc.active = 1
                LEFT JOIN meter_channels mc ON mc.id = tc.channel_id
                LEFT JOIN quantity_defaults qd ON qd.component_id = tc.id
                WHERE s.active = 1
                ORDER BY s.sort_order, tc.sort_order
            """, (effective_date,)).fetchall()
            settings = []
            for row in components:
                settings.append(TariffSetting(
                    kind=TariffSettingKind.RATE,
                    service_key=row["service_key"],
                    component_key=row["component_key"],
                    title=f"{row['service_title']} — {row['component_title']}",
                    unit=_rate_unit(row["charge_kind"], row["unit"]),
                    value=_decimal(row["rate"]), account_key=row["account_key"],
                ))
                if row["charge_kind"] == "quantity":
                    settings.append(TariffSetting(
                        kind=TariffSettingKind.QUANTITY_DEFAULT,
                        service_key=row["service_key"],
                        component_key=row["component_key"],
                        title=f"{row['service_title']} — типовий обсяг",
                        unit=row["unit"], value=_decimal(row["default_value"]),
                        account_key=row["account_key"],
                    ))
            return tuple(settings)

    def has_charges(self, service_keys, period):
        service_keys = tuple(set(service_keys))
        if not service_keys:
            return False
        placeholders = ", ".join("?" for _item in service_keys)
        with self.connection_factory() as conn:
            return conn.execute(
                f"SELECT 1 FROM charges "
                f"WHERE period = ? AND service_key IN ({placeholders}) LIMIT 1",
                (period, *service_keys),
            ).fetchone() is not None

    def month_snapshots(self, effective_date, settings):
        """Return exact per-component history needed for an optimistic month replacement."""
        effective_date = normalize_effective_date(effective_date)
        month = effective_date[:7]
        year, value = map(int, month.split("-"))
        next_month = f"{year + (value == 12):04d}-{(value % 12) + 1:02d}"
        result = {}
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            for setting in settings:
                row = conn.execute("""
                    SELECT id FROM tariff_components
                    WHERE service_key = ? AND key = ? AND active = 1
                """, (setting.service_key, setting.component_key)).fetchone()
                if not row:
                    continue
                inherited = conn.execute("""
                    SELECT value FROM tariff_rates
                    WHERE component_id = ? AND effective_from < ?
                    ORDER BY effective_from DESC LIMIT 1
                """, (row["id"], month + "-01")).fetchone()
                rows = conn.execute("""
                    SELECT effective_from, value FROM tariff_rates
                    WHERE component_id = ? AND effective_from >= ? AND effective_from < ?
                    ORDER BY effective_from
                """, (row["id"], month + "-01", next_month + "-01")).fetchall()
                result[(setting.service_key, setting.component_key)] = TariffMonthSnapshot(
                    _decimal(inherited["value"]) if inherited else None,
                    tuple((item["effective_from"], _decimal(item["value"])) for item in rows),
                    month + "-01",
                )
        return result


def _decimal(value):
    return Decimal(str(value)) if value is not None else None


def _rate_unit(charge_kind, quantity_unit):
    if charge_kind != "fixed" and quantity_unit:
        return f"грн/{quantity_unit}"
    return "грн"
