"""Read legacy period ownership and projected details on the supplied connection."""
from collections import defaultdict

from adapters.normalized_periods import NormalizedPeriodReader


def source_details(conn):
    reader = NormalizedPeriodReader()
    accounts = dict(conn.execute('SELECT service_name,account_number FROM accounts'))
    result = {}
    for row in conn.execute('SELECT s.*, c.period,c.calculated,c.billed FROM charges c JOIN utility_services s ON s.key=c.service_key ORDER BY c.period,s.sort_order,s.key'):
        result[(row['period'], row['key'])] = (reader._details(conn, row['period'], row, accounts), reader._project(conn, row['period'], row, accounts))
    return result


def period_population(conn, manifest):
    """Read-only ownership population, including ledger-only and empty months."""
    services = {s.source_service_key: s for s in manifest.services}
    accounts = {a.source_account_key: a for a in manifest.accounts}
    populations = defaultdict(set)
    for row in conn.execute('SELECT period,service_key FROM charges UNION SELECT r.period,c.service_key FROM meter_readings r JOIN meter_channels c ON c.id=r.channel_id UNION SELECT q.period,c.service_key FROM charge_quantities q JOIN tariff_components c ON c.id=q.component_id'):
        populations[row['period']].add(services[row['service_key']].household_id)
    for table in ('account_payments', 'account_balance_adjustments'):
        for row in conn.execute(f'SELECT period,account_key FROM {table}'):
            populations[row['period']].add(accounts[row['account_key']].household_id)
    return {row['period']: tuple(sorted(populations[row['period']] or {manifest.empty_period_household_id})) for row in conn.execute('SELECT period FROM periods ORDER BY period')}
