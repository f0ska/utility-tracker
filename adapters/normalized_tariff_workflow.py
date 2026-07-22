import db
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from core.period_workflow import PeriodCalculationError, UtilityPeriodInput
from core.services import PaymentStatus
from db_migrations import CURRENT_TARIFF_KEYS, decimal_text


class SQLiteNormalizedTariffWorkflow:
    """Atomically update effective rates and optional unpaid snapshots."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def apply(self, updates, recalculate_unpaid=False):
        updates = tuple(updates)
        identities = [
            (item.service_key, item.component_key, item.effective_from)
            for item in updates
        ]
        if len(identities) != len(set(identities)):
            raise PeriodCalculationError("Tariff rate updates must be unique")

        with self.connection_factory() as conn:
            try:
                service_keys = set()
                for update in updates:
                    update.validate()
                    component = conn.execute("""
                        SELECT tc.id
                        FROM tariff_components tc
                        JOIN utility_services s ON s.key = tc.service_key
                        WHERE tc.service_key = ? AND tc.key = ?
                          AND tc.active = 1 AND s.active = 1
                    """, (update.service_key, update.component_key)).fetchone()
                    if not component:
                        raise PeriodCalculationError(
                            f"Unknown active tariff component: "
                            f"{update.service_key}/{update.component_key}"
                        )
                    conn.execute("""
                        INSERT INTO tariff_rates(component_id, effective_from, value)
                        VALUES (?, ?, ?)
                        ON CONFLICT(component_id, effective_from)
                        DO UPDATE SET value = excluded.value
                    """, (
                        component["id"], update.effective_from,
                        decimal_text(update.value),
                    ))
                    legacy_key = CURRENT_TARIFF_KEYS.get(
                        (update.service_key, update.component_key)
                    )
                    if legacy_key and update.value is not None:
                        conn.execute("""
                            INSERT INTO tariffs(service_name, value) VALUES (?, ?)
                            ON CONFLICT(service_name) DO UPDATE
                            SET value = excluded.value
                        """, (legacy_key, decimal_text(update.value)))
                    service_keys.add(update.service_key)

                if recalculate_unpaid:
                    period_workflow = SQLiteNormalizedPeriodWorkflow(
                        self.connection_factory
                    )
                    for service_key in sorted(service_keys):
                        periods = [row["period"] for row in conn.execute("""
                            SELECT period FROM charges
                            WHERE service_key = ? AND status = ?
                            ORDER BY period
                        """, (service_key, int(PaymentStatus.UNPAID)))]
                        for period in periods:
                            period_workflow._save_utility(
                                conn, period, UtilityPeriodInput(service_key)
                            )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
