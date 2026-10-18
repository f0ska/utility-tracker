"""Catalog reconstruction using a borrowed connection."""
from decimal import Decimal

from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.services import BillingMode


def load_utility_definition(conn, key):
    """Load one catalog definition inside the caller's SQLite transaction."""
    service = conn.execute(
        "SELECT * FROM utility_services WHERE key = ?", (key,)
    ).fetchone()
    if not service:
        return None
    account = conn.execute(
        "SELECT account_number FROM accounts WHERE service_name = ?",
        (service["account_key"],),
    ).fetchone()
    channels = conn.execute("""
        SELECT * FROM meter_channels
        WHERE service_key = ? AND active = 1 ORDER BY sort_order
    """, (key,)).fetchall()
    components = conn.execute("""
        SELECT tc.*, mc.key AS channel_key
        FROM tariff_components tc
        LEFT JOIN meter_channels mc ON mc.id = tc.channel_id
        WHERE tc.service_key = ? AND tc.active = 1
        ORDER BY tc.sort_order
    """, (key,)).fetchall()
    mode = BillingMode(service["catalog_mode"])
    return UtilityDefinition(
        key=service["key"], title=service["title"], billing_mode=mode,
        account_number=account[0] if account else "",
        account_key=service["account_key"],
        reading_account_key=service["reading_account_key"],
        reading_caption=service["reading_caption"],
        empty_description=service["empty_description"],
        sort_order=service["sort_order"], active=bool(service["active"]),
        channels=tuple(
            MeterChannelDefinition(
                row["key"], row["title"], row["unit"], bool(row["show_unit"])
            ) for row in channels
        ),
        components=tuple(
            TariffComponentDefinition(
                key=row["key"], title=row["title"],
                kind=ChargeKind(row["charge_kind"]), unit=row["unit"],
                channel_key=row["channel_key"],
                rates=tuple(
                    TariffRateDefinition(
                        rate["effective_from"],
                        Decimal(rate["value"]) if rate["value"] is not None else None,
                    )
                    for rate in conn.execute("""
                        SELECT effective_from, value FROM tariff_rates
                        WHERE component_id = ? ORDER BY effective_from
                    """, (row["id"],))
                ),
            ) for row in components
        ),
    )
