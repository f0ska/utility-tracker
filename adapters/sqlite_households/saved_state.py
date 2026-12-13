"""Guards for immutable saved periods and scoped charge writes."""
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from adapters.provider_availability import (
    assignment_cutoff,
    list_cutoffs,
)
from core.households import (
    HouseholdError,
    validate_month,
)

from .records import read_service


def saved_months(
    conn: sqlite3.Connection, household_id: str, month: str, next_event: str | None = None,
) -> Iterator[str]:
    from db_household_migration import is_imported_placeholder

    for (saved_month,) in conn.execute(
        'SELECT month FROM household_periods WHERE household_id=? AND month>=? '
        'AND (? IS NULL OR month<?) ORDER BY month',
        (household_id, month, next_event, next_event),
    ):
        if not is_imported_placeholder(conn, household_id, saved_month):
            yield saved_month


def assert_reactivation_preserves_saved_periods(
    conn: sqlite3.Connection, household_id: str, service_id: str,
    month: str, next_event: str | None,
) -> None:
    cutoffs = list_cutoffs(conn)
    for saved_month in saved_months(conn, household_id, month, next_event):
        cutoff = assignment_cutoff(conn, household_id, service_id, saved_month, cutoffs)
        if cutoff is None or saved_month < cutoff:
            raise HouseholdError('Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.')


def has_saved_charges(conn: sqlite3.Connection, household_id: str, service_id: str, month: str, next_event: str | None) -> bool:
    return conn.execute('SELECT 1 FROM household_charges WHERE household_id=? AND service_id=? AND month>=? AND (? IS NULL OR month<?) LIMIT 1', (household_id, service_id, month, next_event, next_event)).fetchone() is not None


@contextmanager
def charge_write_scope(conn: sqlite3.Connection, purpose: str,
                       identities: tuple[tuple[str, str, str], ...]) -> Iterator[None]:
    """Exact accidental-writer guard
    the caller owns transaction/rollback."""
    if not conn.in_transaction:
        raise HouseholdError('Charge scope requires a caller-owned write transaction')
    if purpose not in ('period_save', 'correction') or not isinstance(identities, tuple) or not identities:
        raise HouseholdError('Invalid charge scope')
    if conn.execute('SELECT 1 FROM household_write_scope').fetchone():
        raise HouseholdError('Nested or persisted charge scope')
    if any(not isinstance(identity, tuple) or len(identity) != 3 for identity in identities):
        raise HouseholdError('Invalid charge identity')
    for household, month, service in identities:
        if not isinstance(household, str) or not household.strip() or not isinstance(service, str) or not service.strip():
            raise HouseholdError('Invalid charge identity')
        validate_month(month)
        read_service(conn, household, service)
    if len(set(identities)) != len(identities):
        raise HouseholdError('Duplicate charge identity')
    conn.executemany('INSERT INTO household_write_scope VALUES (?,?,?,?)',
                     [(*identity, purpose) for identity in identities])
    yield
    conn.execute('DELETE FROM household_write_scope')
    if conn.execute('SELECT 1 FROM household_write_scope').fetchone():
        raise HouseholdError('Charge scope cleanup failed')
