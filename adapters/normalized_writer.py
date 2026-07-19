from datetime import datetime

from db_migrations import (
    CHANNELS,
    CHARGE_PREFIXES,
    COMPONENTS,
    CURRENT_TARIFF_KEYS,
    QUANTITY_FIELDS,
    decimal_text,
)


def sync_legacy_period(conn, record):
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
                calculated = excluded.calculated,
                billed = excluded.billed,
                paid = excluded.paid,
                status = excluded.status,
                paid_date = excluded.paid_date
        """, (
            period, service_key,
            decimal_text(record[f"{prefix}_calculated"]),
            decimal_text(record[f"{prefix}_billed"]),
            decimal_text(record[f"{prefix}_paid"]),
            record[f"{prefix}_paid_status"] or 0,
            record[f"{prefix}_paid_date"],
        ))

    rebuild_tariff_history(conn)


def delete_normalized_period(conn, period):
    if not _schema_available(conn):
        return
    conn.execute("DELETE FROM periods WHERE period = ?", (period,))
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
                    (component_id, datetime.now().strftime("%Y-%m"), decimal_text(current[0])),
                )


def _ids(conn, table):
    return {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute(f"SELECT id, service_key, key FROM {table}")
    }


def _schema_available(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'periods'"
    ).fetchone() is not None
