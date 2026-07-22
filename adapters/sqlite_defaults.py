from decimal import Decimal

import db
from core.period_workflow import PeriodCalculationError
from db_migrations import decimal_text


class SQLiteQuantityDefaults:
    """Persist defaults for quantity-based charge components."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def list(self):
        with self.connection_factory() as conn:
            return {
                (row["service_key"], row["component_key"]): Decimal(row["value"])
                for row in conn.execute("""
                    SELECT tc.service_key, tc.key AS component_key, qd.value
                    FROM quantity_defaults qd
                    JOIN tariff_components tc ON tc.id = qd.component_id
                    JOIN utility_services s ON s.key = tc.service_key
                    WHERE tc.active = 1 AND tc.charge_kind = 'quantity'
                      AND s.active = 1
                    ORDER BY tc.service_key, tc.sort_order
                """)
            }

    def save(self, updates, expected_values=None):
        updates = tuple(updates)
        expected_values = expected_values or {}
        identities = [(item.service_key, item.component_key) for item in updates]
        if len(identities) != len(set(identities)):
            raise PeriodCalculationError("Quantity default updates must be unique")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for update in updates:
                    update.validate()
                    component = conn.execute("""
                        SELECT tc.id FROM tariff_components tc
                        JOIN utility_services s ON s.key = tc.service_key
                        WHERE tc.service_key = ? AND tc.key = ?
                          AND tc.charge_kind = 'quantity' AND tc.active = 1
                          AND s.active = 1
                    """, (update.service_key, update.component_key)).fetchone()
                    if not component:
                        raise PeriodCalculationError(
                            f"Unknown active quantity component: "
                            f"{update.service_key}/{update.component_key}"
                        )
                    identity = (update.service_key, update.component_key)
                    if identity in expected_values:
                        current = conn.execute(
                            "SELECT value FROM quantity_defaults "
                            "WHERE component_id = ?",
                            (component["id"],),
                        ).fetchone()
                        current_value = Decimal(current["value"]) if current else None
                        if current_value != expected_values[identity]:
                            raise PeriodCalculationError(
                                "Quantity default changed since the form was opened"
                            )
                    conn.execute("""
                        INSERT INTO quantity_defaults(component_id, value)
                        VALUES (?, ?)
                        ON CONFLICT(component_id) DO UPDATE SET value = excluded.value
                    """, (component["id"], decimal_text(update.value)))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
