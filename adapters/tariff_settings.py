from decimal import Decimal

import db
from core.tariff_settings import TariffSetting, TariffSettingKind
from core.period_workflow import validate_period
from db_migrations import CURRENT_TARIFF_KEYS


class SQLiteTariffSettingsReader:
    """Project all active rate and quantity-default settings for the UI."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def list(self, effective_period):
        validate_period(effective_period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            components = conn.execute("""
                SELECT s.key AS service_key, s.title AS service_title,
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
            """, (effective_period,)).fetchall()
            legacy_tariffs = dict(conn.execute(
                "SELECT service_name, value FROM tariffs"
            ))
            settings = []
            for row in components:
                identity = (row["service_key"], row["component_key"])
                legacy_key = CURRENT_TARIFF_KEYS.get(identity)
                value = (
                    _decimal(legacy_tariffs.get(legacy_key))
                    if legacy_key else _decimal(row["rate"])
                )
                settings.append(TariffSetting(
                    kind=TariffSettingKind.RATE,
                    service_key=row["service_key"],
                    component_key=row["component_key"],
                    title=f"{row['service_title']} — {row['component_title']}",
                    unit=_rate_unit(row["charge_kind"], row["unit"]), value=value,
                    legacy_key=legacy_key,
                ))
                if row["charge_kind"] == "quantity":
                    settings.append(TariffSetting(
                        kind=TariffSettingKind.QUANTITY_DEFAULT,
                        service_key=row["service_key"],
                        component_key=row["component_key"],
                        title=f"{row['service_title']} — типовий обсяг",
                        unit=row["unit"], value=_decimal(row["default_value"]),
                    ))
            return tuple(settings)

    def has_unpaid(self, service_keys):
        service_keys = tuple(set(service_keys))
        if not service_keys:
            return False
        placeholders = ", ".join("?" for _item in service_keys)
        with self.connection_factory() as conn:
            return conn.execute(
                f"SELECT 1 FROM charges WHERE status = 0 "
                f"AND service_key IN ({placeholders}) LIMIT 1",
                service_keys,
            ).fetchone() is not None


def _decimal(value):
    return Decimal(str(value)) if value is not None else None


def _rate_unit(charge_kind, quantity_unit):
    if charge_kind != "fixed" and quantity_unit:
        return f"грн/{quantity_unit}"
    return "грн"
