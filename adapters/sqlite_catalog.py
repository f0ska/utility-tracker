import re
from decimal import Decimal

import db
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.services import BillingMode
from core.tariff_dates import normalize_effective_date
from db_migrations import SERVICES, decimal_text

LEGACY_SERVICE_KEYS = frozenset(service[0] for service in SERVICES)


class SQLiteUtilityCatalog:
    """Persist complete utility definitions behind a small catalog interface."""

    def __init__(self, connection_factory=db.get_connection):
        self.connection_factory = connection_factory

    def save(self, definition: UtilityDefinition) -> None:
        _validate(definition)
        if definition.key in LEGACY_SERVICE_KEYS:
            raise ValueError(
                f"Legacy-owned utility cannot be edited through the catalog yet: "
                f"{definition.key}"
            )
        account_key = definition.account_key or definition.key
        obligation_basis = "calculated" if definition.channels else "billed"
        database_mode = (
            "billed_only" if definition.billing_mode is BillingMode.BILLED_ONLY
            else "calculated"
        )
        with self.connection_factory() as conn:
            try:
                is_new = conn.execute(
                    "SELECT 1 FROM utility_services WHERE key = ?",
                    (definition.key,),
                ).fetchone() is None
                _assert_historical_definition_compatible(conn, definition)
                conn.execute("""
                    INSERT INTO utility_services
                        (key, title, billing_mode, catalog_mode, obligation_basis,
                         account_number, account_key, reading_account_key,
                         reading_caption, empty_description, sort_order, active)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        title = excluded.title,
                        billing_mode = excluded.billing_mode,
                        catalog_mode = excluded.catalog_mode,
                        obligation_basis = excluded.obligation_basis,
                        account_number = excluded.account_number,
                        account_key = excluded.account_key,
                        reading_account_key = excluded.reading_account_key,
                        reading_caption = excluded.reading_caption,
                        empty_description = excluded.empty_description,
                        sort_order = excluded.sort_order,
                        active = excluded.active
                """, (
                    definition.key, definition.title, database_mode,
                    definition.billing_mode.value, obligation_basis,
                    definition.account_number, account_key,
                    definition.reading_account_key,
                    definition.reading_caption, definition.empty_description,
                    definition.sort_order, int(definition.active),
                ))
                conn.execute("""
                    INSERT INTO accounts(service_name, account_number) VALUES (?, ?)
                    ON CONFLICT(service_name) DO UPDATE SET account_number = excluded.account_number
                """, (account_key, definition.account_number))

                conn.execute(
                    "UPDATE meter_channels SET active = 0 WHERE service_key = ?",
                    (definition.key,),
                )
                for order, channel in enumerate(definition.channels):
                    _assert_channel_compatible(conn, definition.key, channel)
                    conn.execute("""
                        INSERT INTO meter_channels
                            (service_key, key, title, unit, show_unit, sort_order, active)
                        VALUES (?, ?, ?, ?, ?, ?, 1)
                        ON CONFLICT(service_key, key) DO UPDATE SET
                            title = excluded.title, unit = excluded.unit,
                            show_unit = excluded.show_unit,
                            sort_order = excluded.sort_order, active = 1
                    """, (
                        definition.key, channel.key, channel.title, channel.unit,
                        int(channel.show_unit), order,
                    ))

                conn.execute(
                    "UPDATE tariff_components SET active = 0 WHERE service_key = ?",
                    (definition.key,),
                )
                for order, component in enumerate(definition.components):
                    channel_id = None
                    if component.channel_key:
                        channel_id = conn.execute("""
                            SELECT id FROM meter_channels
                            WHERE service_key = ? AND key = ? AND active = 1
                        """, (definition.key, component.channel_key)).fetchone()[0]
                    _assert_component_compatible(
                        conn, definition.key, component, channel_id
                    )
                    conn.execute("""
                        INSERT INTO tariff_components
                            (service_key, key, title, charge_kind, unit,
                             channel_id, sort_order, active)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                        ON CONFLICT(service_key, key) DO UPDATE SET
                            title = excluded.title, charge_kind = excluded.charge_kind,
                            unit = excluded.unit, channel_id = excluded.channel_id,
                            sort_order = excluded.sort_order, active = 1
                    """, (
                        definition.key, component.key, component.title,
                        component.kind.value, component.unit, channel_id, order,
                    ))
                    component_id = conn.execute("""
                        SELECT id FROM tariff_components
                        WHERE service_key = ? AND key = ?
                    """, (definition.key, component.key)).fetchone()[0]
                    conn.execute(
                        "DELETE FROM tariff_rates WHERE component_id = ?",
                        (component_id,),
                    )
                    for rate in component.rates:
                        conn.execute("""
                            INSERT INTO tariff_rates(component_id, effective_from, value)
                            VALUES (?, ?, ?)
                        """, (
                            component_id, normalize_effective_date(rate.effective_from),
                            decimal_text(rate.value),
                        ))
                if is_new and definition.active and definition.billing_mode is not BillingMode.METERED:
                    # A fixed or provider-billed service has everything needed
                    # to participate in the current period immediately.
                    from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow  # noqa: I001
                    SQLiteNormalizedPeriodWorkflow(
                        self.connection_factory,
                    ).add_to_latest_period(conn, definition.key)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get(self, key: str) -> UtilityDefinition | None:
        with self.connection_factory() as conn:
            return load_utility_definition(conn, key)

    def list(self) -> tuple[UtilityDefinition, ...]:
        with self.connection_factory() as conn:
            keys = [
                row["key"] for row in conn.execute(
                    "SELECT key FROM utility_services ORDER BY sort_order"
                )
            ]
            definitions = []
            for key in keys:
                definition = load_utility_definition(conn, key)
                if definition is None:
                    raise RuntimeError(
                        f"Catalog definition disappeared while listing: {key}"
                    )
                definitions.append(definition)
            return tuple(definitions)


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


def _validate(definition):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", definition.key):
        raise ValueError("Utility key must use lowercase letters, digits, and underscores")
    channel_keys = [channel.key for channel in definition.channels]
    component_keys = [component.key for component in definition.components]
    for key in channel_keys + component_keys:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise ValueError("Channel and component keys must use lowercase letters, digits, and underscores")
    if len(channel_keys) != len(set(channel_keys)):
        raise ValueError("Meter channel keys must be unique")
    if len(component_keys) != len(set(component_keys)):
        raise ValueError("Tariff component keys must be unique")
    for component in definition.components:
        if component.channel_key and component.channel_key not in channel_keys:
            raise ValueError(f"Unknown meter channel: {component.channel_key}")
        if component.kind is ChargeKind.METERED and not component.channel_key:
            raise ValueError(f"Metered component requires a channel: {component.key}")
        if component.kind is not ChargeKind.METERED and component.channel_key:
            raise ValueError(f"Only metered components may reference a channel: {component.key}")
        try:
            periods = [normalize_effective_date(rate.effective_from) for rate in component.rates]
        except ValueError as error:
            raise ValueError("Tariff effective date must use YYYY-MM-DD") from error
        if len(periods) != len(set(periods)):
            raise ValueError("Tariff effective periods must be unique")
        for rate in component.rates:
            if rate.value is not None and (
                not rate.value.is_finite() or rate.value < 0
            ):
                raise ValueError("Tariff rates must be finite non-negative decimals")


def _assert_channel_compatible(conn, service_key, channel):
    existing = conn.execute("""
        SELECT * FROM meter_channels WHERE service_key = ? AND key = ?
    """, (service_key, channel.key)).fetchone()
    if not existing:
        return
    referenced = conn.execute(
        "SELECT 1 FROM meter_readings WHERE channel_id = ? LIMIT 1", (existing["id"],)
    ).fetchone()
    observed = (existing["title"], existing["unit"], bool(existing["show_unit"]))
    requested = (channel.title, channel.unit, channel.show_unit)
    if referenced and observed != requested:
        raise ValueError(f"Cannot change historically referenced channel: {channel.key}")


def _assert_historical_definition_compatible(conn, definition):
    existing = load_utility_definition(conn, definition.key)
    if not existing:
        return
    from db_metering import enabled
    adopted = enabled(conn) and conn.execute('SELECT 1 FROM metering_active_services WHERE service_key=?', (definition.key,)).fetchone() is not None
    if adopted:
        old_sources = tuple((c.key, c.kind, c.channel_key, c.unit) for c in existing.components)
        new_sources = tuple((c.key, c.kind, c.channel_key, c.unit) for c in definition.components)
        if (not definition.active or existing.channels != definition.channels or old_sources != new_sources
                or existing.account_key != (definition.account_key or definition.key)
                or existing.billing_mode != definition.billing_mode):
            raise ValueError('Activated measurement bindings are pinned')
    has_charges = conn.execute(
        "SELECT 1 FROM charges WHERE service_key = ? LIMIT 1", (definition.key,)
    ).fetchone()
    if existing.active and not definition.active and has_charges:
        raise ValueError("Cannot retire a utility with historical charges")
    requested_account_key = definition.account_key or definition.key
    if has_charges and existing.account_key != requested_account_key:
        raise ValueError(
            f"Cannot change account identity with historical charges: "
            f"{definition.key}"
        )
    if has_charges and (
        existing.billing_mode != definition.billing_mode
        or existing.channels != definition.channels
        or existing.components != definition.components
    ):
        raise ValueError(
            f"Cannot change billing definition with historical charges: {definition.key}"
        )

    requested_channels = {channel.key for channel in definition.channels}
    for row in conn.execute("""
        SELECT id, key FROM meter_channels
        WHERE service_key = ? AND active = 1
    """, (definition.key,)):
        if row["key"] not in requested_channels and conn.execute(
            "SELECT 1 FROM meter_readings WHERE channel_id = ? LIMIT 1", (row["id"],)
        ).fetchone():
            raise ValueError(f"Cannot remove historically referenced channel: {row['key']}")

    requested_components = {component.key for component in definition.components}
    for row in conn.execute("""
        SELECT id, key FROM tariff_components
        WHERE service_key = ? AND active = 1
    """, (definition.key,)):
        if row["key"] in requested_components:
            continue
        referenced = conn.execute("""
            SELECT 1 FROM tariff_rates WHERE component_id = ?
            UNION ALL
            SELECT 1 FROM charge_quantities WHERE component_id = ?
            UNION ALL
            SELECT 1 FROM quantity_defaults WHERE component_id = ? LIMIT 1
        """, (row["id"], row["id"], row["id"])).fetchone()
        if referenced:
            raise ValueError(f"Cannot remove historically referenced component: {row['key']}")


def _assert_component_compatible(conn, service_key, component, channel_id):
    existing = conn.execute("""
        SELECT * FROM tariff_components WHERE service_key = ? AND key = ?
    """, (service_key, component.key)).fetchone()
    if not existing:
        return
    referenced = conn.execute("""
        SELECT 1 FROM tariff_rates WHERE component_id = ?
        UNION ALL
        SELECT 1 FROM charge_quantities WHERE component_id = ?
        UNION ALL
        SELECT 1 FROM quantity_defaults WHERE component_id = ? LIMIT 1
    """, (existing["id"], existing["id"], existing["id"])).fetchone()
    observed = (
        existing["title"], existing["charge_kind"], existing["unit"],
        existing["channel_id"],
    )
    requested = (
        component.title, component.kind.value, component.unit, channel_id,
    )
    if referenced and observed != requested:
        raise ValueError(f"Cannot change historically referenced component: {component.key}")
