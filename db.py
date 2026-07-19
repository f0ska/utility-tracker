import sqlite3
from contextlib import contextmanager
from datetime import datetime

from paths import database_path
from db_migrations import CHARGE_PREFIXES, migrate_normalized_schema
from adapters.normalized_writer import delete_normalized_period, sync_legacy_period

DB_PATH = database_path()

# Whitelist of all valid column names for the readings table.
# This prevents potential issues from unexpected keys in reading_data dicts.
READINGS_COLUMNS = frozenset({
    'id', 'period', 'created_at',
    # Electricity
    'elec_day_reading', 'elec_night_reading', 'elec_day_tariff', 'elec_night_tariff',
    'elec_calculated', 'elec_billed', 'elec_paid', 'elec_paid_status', 'elec_paid_date',
    # Gas (Consumption)
    'gas_reading', 'gas_tariff', 'gas_calculated', 'gas_billed',
    'gas_paid', 'gas_paid_status', 'gas_paid_date',
    # Gas (Distribution)
    'gas_dist_volume', 'gas_dist_tariff', 'gas_dist_calculated', 'gas_dist_billed',
    'gas_dist_paid', 'gas_dist_paid_status', 'gas_dist_paid_date',
    # Water
    'water_reading', 'water_supply_tariff', 'water_drainage_tariff', 'water_sub_tariff',
    'water_calculated', 'water_billed', 'water_paid', 'water_paid_status', 'water_paid_date',
    # Garbage
    'garbage_tariff', 'garbage_calculated', 'garbage_billed',
    'garbage_paid', 'garbage_paid_status', 'garbage_paid_date',
})

PAYMENT_PREFIXES = ("elec", "gas", "gas_dist", "water", "garbage")


@contextmanager
def get_connection():
    """Context manager that yields a SQLite connection with row factory enabled.
    Guarantees the connection is closed even if an exception occurs.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    """Initializes the database schema and seeds initial tariffs if empty."""
    with get_connection() as conn:
        cursor = conn.cursor()
        # Create readings table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL UNIQUE, -- YYYY-MM

            -- Electricity
            elec_day_reading REAL,
            elec_night_reading REAL,
            elec_day_tariff REAL,
            elec_night_tariff REAL,
            elec_calculated REAL,
            elec_billed REAL,
            elec_paid REAL,
            elec_paid_status INTEGER DEFAULT 0, -- 0=Unpaid, 1=Paid, 2=Prepaid/Skip
            elec_paid_date TEXT,

            -- Gas (Consumption)
            gas_reading REAL,
            gas_tariff REAL,
            gas_calculated REAL,
            gas_billed REAL,
            gas_paid REAL,
            gas_paid_status INTEGER DEFAULT 0,
            gas_paid_date TEXT,

            -- Gas (Distribution)
            gas_dist_volume REAL,
            gas_dist_tariff REAL,
            gas_dist_calculated REAL,
            gas_dist_billed REAL,
            gas_dist_paid REAL,
            gas_dist_paid_status INTEGER DEFAULT 0,
            gas_dist_paid_date TEXT,

            -- Water
            water_reading REAL,
            water_supply_tariff REAL,
            water_drainage_tariff REAL,
            water_sub_tariff REAL,
            water_calculated REAL,
            water_billed REAL,
            water_paid REAL,
            water_paid_status INTEGER DEFAULT 0,
            water_paid_date TEXT,

            -- Garbage
            garbage_tariff REAL,
            garbage_calculated REAL,
            garbage_billed REAL,
            garbage_paid REAL,
            garbage_paid_status INTEGER DEFAULT 0,
            garbage_paid_date TEXT,

            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Create tariffs table (only once — removed duplicate that was here before)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS tariffs (
            service_name TEXT PRIMARY KEY,
            value REAL NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Seed default tariffs if empty
        cursor.execute("SELECT COUNT(*) as cnt FROM tariffs")
        if cursor.fetchone()['cnt'] == 0:
            default_tariffs = [
                ('electricity_day', 4.32),
                ('electricity_night', 2.16),
                ('gas', 7.95689),
                ('gas_distribution', 1.848),
                ('gas_distribution_volume', 70.66),
                ('water_supply', 14.17),
                ('water_drainage', 13.22),
                ('water_subscription', 28.10),
                ('garbage', 118.07)
            ]
            cursor.executemany(
                "INSERT INTO tariffs (service_name, value) VALUES (?, ?)",
                default_tariffs
            )
        else:
            # Migration: Ensure the gas distribution volume exists even if DB was already seeded
            cursor.execute("INSERT OR IGNORE INTO tariffs (service_name, value) VALUES ('gas_distribution_volume', 70.66)")

        # Create accounts table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            service_name TEXT PRIMARY KEY,
            account_number TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Seed default accounts if empty
        cursor.execute("SELECT COUNT(*) as cnt FROM accounts")
        if cursor.fetchone()['cnt'] == 0:
            default_services = [
                ('electricity', ''),
                ('gas', ''),
                ('gas_dist', ''),
                ('water', ''),
                ('garbage', '')
            ]
            cursor.executemany(
                "INSERT INTO accounts (service_name, account_number) VALUES (?, ?)",
                default_services
            )

        for prefix in PAYMENT_PREFIXES:
            cursor.execute(f"UPDATE readings SET {prefix}_paid = 0.0 WHERE {prefix}_paid IS NULL")
            cursor.execute(f"UPDATE readings SET {prefix}_paid_status = 0 WHERE {prefix}_paid_status IS NULL")

        conn.commit()

        # Additive normalized schema; legacy tables remain the active write path.
        migrate_normalized_schema(conn)


def _reject_dependent_reading_change(conn, reading_data, existing_record):
    meter_fields = (
        "elec_day_reading", "elec_night_reading", "gas_reading", "water_reading",
    )
    changed = any(
        field in reading_data
        and reading_data[field] != (existing_record[field] if existing_record else None)
        for field in meter_fields
    )
    if changed and conn.execute(
        "SELECT 1 FROM readings WHERE period > ? LIMIT 1",
        (reading_data["period"],),
    ).fetchone():
        raise ValueError("Cannot change meter readings with later history")

# Tariffs CRUD
def get_all_tariffs():
    """Fetches all current tariffs as a dictionary."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT service_name, value FROM tariffs")
        rows = cursor.fetchall()
    return {row['service_name']: row['value'] for row in rows}


def update_tariff(service_name, value):
    """Updates a tariff value."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE tariffs SET value = ?, updated_at = CURRENT_TIMESTAMP WHERE service_name = ?",
            (value, service_name)
        )
        conn.commit()


# Accounts CRUD
def get_all_accounts():
    """Fetches all personal account numbers as a dictionary."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT service_name, account_number FROM accounts")
        rows = cursor.fetchall()
    return {row['service_name']: row['account_number'] for row in rows}


def update_account(service_name, account_number):
    """Updates a personal account number."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO accounts (service_name, account_number, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
            (service_name, account_number)
        )
        conn.commit()


# Readings CRUD
def get_all_readings():
    """Fetches all readings ordered by period descending."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM readings ORDER BY period DESC")
        rows = [dict(r) for r in cursor.fetchall()]
    return rows


def get_reading(period):
    """Fetches a specific reading by period (YYYY-MM). Returns None if not found."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM readings WHERE period = ?", (period,))
        row = cursor.fetchone()
    return dict(row) if row else None


def get_previous_reading(period):
    """Gets the chronologically immediate previous reading before the specified period."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM readings WHERE period < ? ORDER BY period DESC LIMIT 1",
            (period,)
        )
        row = cursor.fetchone()
    return dict(row) if row else None


def save_reading(reading_data, snapshot_lines=False):
    """Save one legacy record and its normalized projection atomically."""
    with get_connection() as conn:
        _save_reading(conn, reading_data, snapshot_lines=snapshot_lines)
        conn.commit()


def save_readings_with_tariffs(tariffs, records):
    """Atomically update multiple tariffs and recalculated legacy periods."""
    with get_connection() as conn:
        try:
            for service_name, value in tariffs.items():
                cursor = conn.execute(
                    """UPDATE tariffs
                       SET value = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE service_name = ?""",
                    (value, service_name),
                )
                if cursor.rowcount != 1:
                    raise ValueError(f"Unknown tariff: {service_name}")
            for record in records:
                _save_reading(conn, record, snapshot_lines=True)
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _save_reading(conn, reading_data, snapshot_lines=False):
    if not reading_data.get("period"):
        raise ValueError("reading_data must include a non-empty period")

    for prefix in PAYMENT_PREFIXES:
        paid_field = f"{prefix}_paid"
        status_field = f"{prefix}_paid_status"
        if paid_field in reading_data and reading_data[paid_field] is None:
            reading_data[paid_field] = 0.0
        if status_field in reading_data and reading_data[status_field] is None:
            reading_data[status_field] = 0

    cursor = conn.cursor()
    existing_record = cursor.execute(
        "SELECT * FROM readings WHERE period = ?", (reading_data["period"],)
    ).fetchone()
    if snapshot_lines:
        _reject_dependent_reading_change(conn, reading_data, existing_record)

    writable_columns = READINGS_COLUMNS - {"id", "created_at"}
    fields = [field for field in reading_data if field in writable_columns]
    if "period" not in fields:
        fields.insert(0, "period")

    placeholders = ", ".join("?" for _field in fields)
    update_fields = [field for field in fields if field != "period"]
    if update_fields:
        assignments = ", ".join(
            f"{field} = excluded.{field}" for field in update_fields
        )
        query = f"""
            INSERT INTO readings ({", ".join(fields)})
            VALUES ({placeholders})
            ON CONFLICT(period) DO UPDATE SET {assignments}
        """
    else:
        query = f"""
            INSERT OR IGNORE INTO readings ({", ".join(fields)})
            VALUES ({placeholders})
        """

    cursor.execute(query, [reading_data[field] for field in fields])
    complete_record = cursor.execute(
        "SELECT * FROM readings WHERE period = ?", (reading_data["period"],)
    ).fetchone()
    sync_legacy_period(conn, complete_record, snapshot_lines=snapshot_lines)


def delete_reading(period):
    """Delete one legacy period and its normalized projection atomically."""
    with get_connection() as conn:
        conn.execute("DELETE FROM readings WHERE period = ?", (period,))
        delete_normalized_period(conn, period)
        conn.commit()


def get_unpaid_readings():
    """Return legacy calculation records selected by normalized payment state."""
    with get_connection() as conn:
        rows = [dict(row) for row in conn.execute("""
            SELECT r.* FROM readings r
            WHERE EXISTS (
                SELECT 1 FROM charges c
                WHERE c.period = r.period AND c.status = 0
                  AND c.service_key IN (
                      'electricity', 'gas', 'gas_dist', 'water', 'garbage'
                  )
            )
            ORDER BY r.period DESC
        """)]
        for record in rows:
            charges = conn.execute("""
                SELECT service_key, billed, paid, status, paid_date
                FROM charges WHERE period = ?
            """, (record["period"],))
            for charge in charges:
                prefix = CHARGE_PREFIXES.get(charge["service_key"])
                if prefix is None:
                    continue
                record[f"{prefix}_billed"] = charge["billed"]
                record[f"{prefix}_paid"] = charge["paid"]
                record[f"{prefix}_paid_status"] = charge["status"]
                record[f"{prefix}_paid_date"] = charge["paid_date"]
    return rows


def get_readings_in_range(start_period, end_period):
    """Fetches readings between start_period and end_period (inclusive) ordered chronologically."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM readings WHERE period >= ? AND period <= ? ORDER BY period ASC",
            (start_period, end_period)
        )
        rows = [dict(r) for r in cursor.fetchall()]
    return rows
