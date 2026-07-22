from decimal import Decimal

from core.billing import (
    BillingPlan,
    FixedCharge,
    MeteredCharge,
    UsageCharge,
    calculate_bill,
)

from db_migrations import (
    CHANNELS,
    CHARGE_PREFIXES,
    COMPONENTS,
    CURRENT_TARIFF_KEYS,
    QUANTITY_FIELDS,
    decimal_text,
    default_entry_period,
)


def sync_legacy_period(conn, record, snapshot_lines=False):
    """Atomically derive normalized rows from one complete legacy period."""
    if not _schema_available(conn):
        return

    period = record["period"]
    conn.execute("INSERT OR IGNORE INTO periods(period) VALUES (?)", (period,))
    channel_ids = _ids(conn, "meter_channels")
    component_ids = _ids(conn, "tariff_components")

    for service, key, _title, _unit, field, _order in CHANNELS:
        channel_id = channel_ids[(service, key)]
        value = record[field]
        if value is None:
            conn.execute(
                "DELETE FROM meter_readings WHERE period = ? AND channel_id = ?",
                (period, channel_id),
            )
        else:
            conn.execute("""
                INSERT INTO meter_readings(period, channel_id, value) VALUES (?, ?, ?)
                ON CONFLICT(period, channel_id) DO UPDATE SET value = excluded.value
            """, (period, channel_id, decimal_text(value)))

    for component_key, field in QUANTITY_FIELDS.items():
        component_id = component_ids[component_key]
        value = record[field]
        if value is None:
            conn.execute(
                "DELETE FROM charge_quantities WHERE period = ? AND component_id = ?",
                (period, component_id),
            )
        else:
            conn.execute("""
                INSERT INTO charge_quantities(period, component_id, value) VALUES (?, ?, ?)
                ON CONFLICT(period, component_id) DO UPDATE SET value = excluded.value
            """, (period, component_id, decimal_text(value)))

    for service_key, prefix in CHARGE_PREFIXES.items():
        conn.execute("""
            INSERT INTO charges(period, service_key, calculated, billed, paid, status, paid_date)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(period, service_key) DO UPDATE SET
                calculated = excluded.calculated
        """, (
            period, service_key,
            decimal_text(record[f"{prefix}_calculated"]),
            decimal_text(record[f"{prefix}_billed"]),
            decimal_text(record[f"{prefix}_paid"]),
            record[f"{prefix}_paid_status"] or 0,
            record[f"{prefix}_paid_date"],
        ))

    if not _normalized_authoritative(conn):
        rebuild_tariff_history(conn)
    if snapshot_lines:
        rebuild_legacy_charge_lines(conn, record)


def delete_normalized_period(conn, period):
    if not _schema_available(conn):
        return
    conn.execute("DELETE FROM periods WHERE period = ?", (period,))
    if not _normalized_authoritative(conn):
        rebuild_tariff_history(conn)


def rebuild_tariff_history(conn):
    """Rebuild applied legacy tariff transitions after any period edit."""
    component_ids = _ids(conn, "tariff_components")
    rows = conn.execute("SELECT * FROM readings ORDER BY period").fetchall()
    legacy_component_ids = [
        component_ids[(service, key)]
        for service, key, *_rest in COMPONENTS
    ]
    placeholders = ", ".join("?" for _item in legacy_component_ids)
    conn.execute(
        f"DELETE FROM tariff_rates WHERE component_id IN ({placeholders})",
        legacy_component_ids,
    )
    missing = object()

    for service, key, _title, _kind, _channel, field, _order in COMPONENTS:
        previous = missing
        component_id = component_ids[(service, key)]
        for row in rows:
            value = decimal_text(row[field])
            if value != previous:
                conn.execute(
                    "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
                    (component_id, row["period"], value),
                )
                previous = value

        if previous is missing:
            tariff_key = CURRENT_TARIFF_KEYS[(service, key)]
            current = conn.execute(
                "SELECT value FROM tariffs WHERE service_name = ?", (tariff_key,)
            ).fetchone()
            if current:
                conn.execute(
                    "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
                    (component_id, default_entry_period(), decimal_text(current[0])),
                )


def rebuild_legacy_charge_lines(conn, record):
    """Snapshot authoritative legacy calculations inside their write transaction."""
    period = record["period"]
    previous = conn.execute(
        "SELECT * FROM readings WHERE period < ? ORDER BY period DESC LIMIT 1",
        (period,),
    ).fetchone()
    calculations = _legacy_calculations(record, previous)
    components = {
        (row["service_key"], row["key"]): row
        for row in conn.execute("""
            SELECT service_key, key, title, charge_kind, unit
            FROM tariff_components
        """)
    }
    legacy_services = tuple(CHARGE_PREFIXES)
    placeholders = ", ".join("?" for _service in legacy_services)
    conn.execute(
        f"DELETE FROM charge_lines WHERE period = ? "
        f"AND service_key IN ({placeholders})",
        (period, *legacy_services),
    )

    for service_key, calculation in calculations.items():
        expected = record[f"{CHARGE_PREFIXES[service_key]}_calculated"]
        if expected is None or Decimal(str(expected)) != calculation.total:
            raise RuntimeError(
                f"Legacy charge lines do not reconcile: {period}/{service_key}"
            )
        for index, line in enumerate(calculation.lines):
            component = components[(service_key, line.name)]
            conn.execute("""
                INSERT INTO charge_lines
                    (period, service_key, line_index, component_key, title,
                     charge_kind, unit, quantity, rate, amount)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                period, service_key, index, component["key"], component["title"],
                component["charge_kind"], component["unit"],
                decimal_text(line.consumption), decimal_text(line.rate),
                decimal_text(line.amount),
            ))


def _legacy_calculations(record, previous):
    previous = previous or {}
    calculations = {}

    day = record["elec_day_reading"]
    night = record["elec_night_reading"]
    if day is not None and night is not None:
        calculations["electricity"] = calculate_bill(BillingPlan.from_lines(
            metered=(
                MeteredCharge(
                    "night", night,
                    previous["elec_night_reading"] if previous and previous["elec_night_reading"] is not None else night,
                    record["elec_night_tariff"],
                ),
                MeteredCharge(
                    "day", day,
                    previous["elec_day_reading"] if previous and previous["elec_day_reading"] is not None else day,
                    record["elec_day_tariff"],
                ),
            ),
        ))

    gas = record["gas_reading"]
    previous_gas = previous["gas_reading"] if previous else None
    if gas is not None and previous_gas is not None:
        calculations["gas"] = calculate_bill(BillingPlan.from_lines(
            metered=(MeteredCharge(
                "usage", gas, previous_gas, record["gas_tariff"]
            ),),
        ))

    volume = record["gas_dist_volume"]
    if volume is not None and record["gas_dist_tariff"] is not None:
        calculations["gas_dist"] = calculate_bill(BillingPlan.from_lines(
            usage=(UsageCharge(
                "distribution", volume, record["gas_dist_tariff"]
            ),),
        ))

    water = record["water_reading"]
    previous_water = previous["water_reading"] if previous else None
    if water is not None and previous_water is not None:
        calculations["water"] = calculate_bill(BillingPlan.from_lines(
            metered=(
                MeteredCharge(
                    "supply", water, previous_water,
                    record["water_supply_tariff"],
                ),
                MeteredCharge(
                    "drainage", water, previous_water,
                    record["water_drainage_tariff"],
                ),
            ),
            fixed=(FixedCharge(
                "subscription", record["water_sub_tariff"]
            ),),
        ))
    return calculations


def _ids(conn, table):
    return {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute(f"SELECT id, service_key, key FROM {table}")
    }


def _schema_available(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'periods'"
    ).fetchone() is not None


def _normalized_authoritative(conn):
    return conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'normalized_state'
    """).fetchone() is not None and conn.execute("""
        SELECT 1 FROM normalized_state
        WHERE key = 'authoritative' AND value = '1'
    """).fetchone() is not None
