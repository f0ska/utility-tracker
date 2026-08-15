from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

import db
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from core.period_workflow import PeriodCalculationError
from core.tariff_dates import normalize_effective_date
from core.tariff_workflow import TariffMonthSnapshot, plan_tariff_month
from db_migrations import decimal_text


class SQLiteNormalizedTariffWorkflow:
    """Atomically update effective rates and optional charge snapshots."""

    def __init__(self, connection_factory=db.get_connection, clock=None):
        self.connection_factory = connection_factory
        self._clock = clock

    def apply(self, updates, expected_values=None, requested_recalculation_target=None,
              expected_snapshots=None) -> "TariffApplyResult":
        """Save rates and, only for the current prior month, recalculate snapshots."""
        updates = tuple(
            replace(update, effective_from=_canonical_effective_date(update))
            for update in updates
        )
        expected_values = expected_values or {}
        expected_snapshots = expected_snapshots or {}
        identities = [
            (item.service_key, item.component_key, item.effective_from)
            for item in updates
        ]
        if len(identities) != len(set(identities)):
            raise PeriodCalculationError("Tariff rate updates must be unique")
        with self.connection_factory() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                target_period = _previous_period(self._now())
                service_keys = set()
                changed_services = set()
                resolved = []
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
                    identity = (update.service_key, update.component_key)
                    if identity in expected_values:
                        current = conn.execute("""
                            SELECT tr.value FROM tariff_rates tr
                            WHERE tr.component_id = ? AND tr.effective_from <= ?
                            ORDER BY tr.effective_from DESC LIMIT 1
                        """, (component["id"], normalize_effective_date(update.effective_from))).fetchone()
                        current_value = (
                            Decimal(current["value"]) if current else None
                        )
                        if current_value != expected_values[identity]:
                            raise PeriodCalculationError(
                                "Tariff changed since the form was opened"
                            )
                    snapshot = expected_snapshots.get(identity)
                    plan = None
                    if snapshot is not None:
                        actual = _month_snapshot(conn, component["id"], update.effective_from)
                        if actual != snapshot:
                            raise PeriodCalculationError("Tariff changed since the form was opened")
                        plan = plan_tariff_month(actual, update.effective_from, update.value)
                    resolved.append((update, component["id"], snapshot, plan))
                    service_keys.add(update.service_key)

                for update, component_id, snapshot, plan in resolved:
                    if snapshot is None:
                        conn.execute("""
                            INSERT INTO tariff_rates(component_id, effective_from, value)
                            VALUES (?, ?, ?)
                            ON CONFLICT(component_id, effective_from)
                            DO UPDATE SET value = excluded.value
                        """, (
                            component_id, normalize_effective_date(update.effective_from),
                            decimal_text(update.value),
                        ))
                        changed_services.add(update.service_key)
                    elif plan is not None and plan.changed:
                        month = update.effective_from[:7]
                        next_month = _next_month(month)
                        conn.execute("""
                            DELETE FROM tariff_rates
                            WHERE component_id = ? AND effective_from >= ? AND effective_from < ?
                        """, (component_id, month + "-01", next_month + "-01"))
                        conn.executemany("""
                            INSERT INTO tariff_rates(component_id, effective_from, value)
                            VALUES (?, ?, ?)
                        """, ((component_id, when, decimal_text(value))
                              for when, value in plan.rows))
                        changed_services.add(update.service_key)

                recalculated = []
                skipped = []
                recalculation_is_current = (
                    requested_recalculation_target == target_period
                    and all(
                        normalize_effective_date(item.effective_from)[:7] == requested_recalculation_target
                        for item in updates
                    )
                )
                if recalculation_is_current:
                    period_workflow = SQLiteNormalizedPeriodWorkflow(
                        self.connection_factory
                    )
                    for service_key in sorted(changed_services):
                        if _has_target_charge(conn, target_period, service_key):
                            period_workflow.recalculate_existing_charge(
                                conn, target_period, service_key
                            )
                            recalculated.append(service_key)
                        else:
                            skipped.append((service_key, "no charge for the target period"))
                elif requested_recalculation_target is not None:
                    skipped.extend(
                        (service_key, "requested recalculation target is not current")
                        for service_key in sorted(service_keys)
                    )
                conn.commit()
                return TariffApplyResult(tuple(recalculated), tuple(skipped))
            except Exception:
                conn.rollback()
                raise

    def _now(self):
        if self._clock is not None:
            return self._clock()
        from datetime import datetime
        return datetime.now()


@dataclass(frozen=True)
class TariffApplyResult:
    recalculated_services: tuple[str, ...]
    skipped_services: tuple[tuple[str, str], ...]


def _previous_period(now):
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _has_target_charge(conn, period, service_key):
    return conn.execute("""
        SELECT 1 FROM charges WHERE period = ? AND service_key = ?
    """, (period, service_key)).fetchone() is not None


def _canonical_effective_date(update):
    update.validate()
    return normalize_effective_date(update.effective_from)


def _month_snapshot(conn, component_id, effective_date):
    month = normalize_effective_date(effective_date)[:7]
    next_month = _next_month(month)
    inherited = conn.execute("""
        SELECT value FROM tariff_rates
        WHERE component_id = ? AND effective_from < ?
        ORDER BY effective_from DESC LIMIT 1
    """, (component_id, month + "-01")).fetchone()
    rows = conn.execute("""
        SELECT effective_from, value FROM tariff_rates
        WHERE component_id = ? AND effective_from >= ? AND effective_from < ?
        ORDER BY effective_from
    """, (component_id, month + "-01", next_month + "-01")).fetchall()
    return TariffMonthSnapshot(
        Decimal(inherited["value"]) if inherited and inherited["value"] is not None else None,
        tuple((row["effective_from"], Decimal(row["value"]) if row["value"] is not None else None)
              for row in rows),
        month + "-01",
    )


def _next_month(month):
    year, value = map(int, month.split("-"))
    return f"{year + (value == 12):04d}-{(value % 12) + 1:02d}"
