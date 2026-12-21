"""Connection-level household, service and history queries."""
import sqlite3
from dataclasses import replace
from datetime import date

from core.households import (
    HouseholdConflictError,
    HouseholdError,
    HouseholdService,
    ServiceActivity,
    ServiceAssignment,
)


def required_name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HouseholdError('A nonempty name is required')
    return value.strip()


def identity_rows(conn, table, column, identities):
    """Retain presence and exact values, in a deterministic immutable order."""
    identities = tuple(sorted(set(identities)))
    if not identities:
        return (table, ())
    marks = ','.join('?' for _ in identities)
    rows = tuple(sorted((tuple(r) for r in conn.execute(f'SELECT * FROM {table} WHERE {column} IN ({marks})', identities)), key=repr))
    return (table, rows)


def require_household_status(conn: sqlite3.Connection, household_id: str, *, archived: bool | None = None) -> None:
    row = conn.execute(
        'SELECT a.household_id IS NOT NULL FROM metering_households h '
        'LEFT JOIN household_archive_status a USING(household_id) WHERE h.household_id=?',
        (household_id,),
    ).fetchone()
    if row is None:
        raise HouseholdError('Оселю не знайдено')
    if archived is not None and bool(row[0]) != archived:
        raise HouseholdConflictError('Стан оселі змінився. Відкрийте форму знову')


def retired_provider_interval(conn, household, service, month):
    return conn.execute(
        'SELECT 1 FROM household_provider_handoffs WHERE household_id=? AND retiring_service_id=? AND month<=?',
        (household, service, month),
    ).fetchone() is not None


def provider_interval_bounds(conn, household_id, service_id) -> tuple[date | None, date | None]:
    boundaries = conn.execute(
        'SELECT (SELECT switch_date FROM household_provider_handoffs WHERE household_id=? AND successor_service_id=?), '
        '(SELECT switch_date FROM household_provider_handoffs WHERE household_id=? AND retiring_service_id=?)',
        (household_id, service_id, household_id, service_id),
    ).fetchone()
    starts, ends = (date.fromisoformat(value) if value else None for value in boundaries)
    return starts, ends


def read_service(conn: sqlite3.Connection, household_id: str, service_id: str) -> HouseholdService:
    row = conn.execute('SELECT service_id,household_id,preset_key,preset_version,title,sort_order,revision,catalog_service_id FROM household_services WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone()
    if row is None:
        raise HouseholdError('Unknown or foreign service')
    starts, ends = provider_interval_bounds(conn, household_id, service_id)
    return HouseholdService(*row, starts_on=starts, ends_on=ends)

def read_histories(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
    assignments = tuple(ServiceAssignment(*r) for r in conn.execute('SELECT household_id,service_id,effective_month,account_id,plan_id,submission_supplier_account_id,revision,billing_method,provider_id FROM household_assignments WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
    projected = []
    for assignment in assignments:
        if assignment.billing_method is None:
            kinds = {r[0] for r in conn.execute('SELECT charge_kind FROM household_plan_components WHERE plan_id=?', (assignment.plan_id,))}
            method = 'legacy_quantity' if 'quantity' in kinds else ('metered' if 'metered' in kinds else 'fixed')
            account = conn.execute('SELECT s.supplier_id FROM household_accounts a LEFT JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.account_id=?', (assignment.account_id,)).fetchone()
            assignment = replace(assignment, billing_method=method, provider_id=assignment.provider_id or (account[0] if account else None))
        projected.append(assignment)
    assignments = tuple(projected)
    activity = tuple(ServiceActivity(r[0], r[1], r[2], bool(r[3]), r[4]) for r in conn.execute('SELECT household_id,service_id,effective_month,active,revision FROM household_activity WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
    return assignments, activity


def require_revision(service: HouseholdService, expected_revision: int) -> None:
    if type(expected_revision) is not int or service.revision != expected_revision:
        raise HouseholdConflictError('Service revision changed')


def retain_displaced_account(conn, household_id, service_id, month, new_account_id):
    conn.execute("""
        INSERT INTO household_displaced_accounts(household_id, service_id, account_id)
        SELECT household_id, service_id, account_id FROM household_assignments
        WHERE household_id=? AND service_id=? AND effective_month=? AND account_id<>?
        ON CONFLICT(household_id, service_id, account_id) DO NOTHING
    """, (household_id, service_id, month, new_account_id))
