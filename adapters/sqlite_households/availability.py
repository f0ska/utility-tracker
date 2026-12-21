"""Connection-level provider and subscription availability queries."""

from adapters.provider_availability import (
    assignment_cutoff,
    list_cutoffs,
)
from core.households import (
    HouseholdError,
)
from core.metering_records import (
    Supplier,
)
from core.service_catalogue import (
    CatalogService,
    ProviderService,
    assert_provider_service_available,
    effective_provider_cutoff,
)

from .records import provider_interval_bounds, retired_provider_interval


def require_available_provider_service(conn, provider_id, catalog_service_id, month=None):
    p = conn.execute('SELECT supplier_id,name FROM metering_suppliers WHERE supplier_id=?', (provider_id,)).fetchone()
    s = conn.execute('SELECT catalog_service_id,title,revision,archived FROM utility_catalog_services WHERE catalog_service_id=?', (catalog_service_id,)).fetchone()
    m = conn.execute('SELECT provider_id,catalog_service_id,active,revision FROM utility_provider_services WHERE provider_id=? AND catalog_service_id=?', (provider_id, catalog_service_id)).fetchone()
    if p is None or s is None or m is None:
        raise HouseholdError('Provider service configuration required')
    assert_provider_service_available(CatalogService(s[0], s[1], s[2], bool(s[3])), ProviderService(m[0], m[1], bool(m[2]), m[3]), Supplier(*p))
    if month is not None:
        cutoff = effective_provider_cutoff(list_cutoffs(conn), provider_id, catalog_service_id)
        if cutoff is not None and month >= cutoff:
            raise HouseholdError(f'Provider service is unavailable from {cutoff}')
    return s


def service_collecting(conn, household, service, month, *, include_retiring=False, observed_on=None):
    if observed_on is not None:
        starts, ends = provider_interval_bounds(conn, household, service)
        if starts is not None and observed_on < starts:
            return False
        if ends is not None and observed_on >= ends:
            return False
    elif not include_retiring and retired_provider_interval(conn, household, service, month):
        return False
    activity = conn.execute(
        'SELECT active FROM household_activity WHERE household_id=? AND service_id=? '
        'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
        (household, service, month),
    ).fetchone()
    if activity is None or not activity[0]:
        return False
    cutoff = assignment_cutoff(conn, household, service, month)
    return cutoff is None or month < cutoff
