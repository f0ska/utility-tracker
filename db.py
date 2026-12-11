import sqlite3
from contextlib import contextmanager
from datetime import datetime

from db_migrations import CATALOGUE_DATABASE_ORIGIN, migrate_normalized_schema

# Deliberately lazy: importing framework-neutral composition must not select a
# GTK storage location. GTK resolves this on its first actual database use.
DB_PATH = None

# Whitelist of all valid column names for the readings table.
# This prevents potential issues from unexpected keys in reading_data dicts.
PAYMENT_PREFIXES = ("elec", "gas", "gas_dist", "water", "garbage")


def _active_database_path():
    global DB_PATH
    if DB_PATH is None:
        from paths import database_path
        DB_PATH = database_path()
    return DB_PATH


@contextmanager
def get_connection(database=None):
    """Context manager that yields a SQLite connection with row factory enabled.
    Guarantees the connection is closed even if an exception occurs.
    """
    conn = sqlite3.connect(_active_database_path() if database is None else database)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


def connection_factory(database):
    """Return connections bound to one already-selected database path."""
    @contextmanager
    def connections():
        with get_connection(database) as connection:
            yield connection
    return connections


_CREATE_SOURCE_SCHEMA = """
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
);

CREATE TABLE IF NOT EXISTS tariffs (
    service_name TEXT PRIMARY KEY,
    value REAL NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS accounts (
    service_name TEXT PRIMARY KEY,
    account_number TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def init_db(database=None, now: datetime | None = None, *, catalogue_only=False, desktop=False):
    """Open compatible storage, creating empty accounting schema for a new desktop."""
    with get_connection(database) as conn:
        origin = _database_origin(conn)
        empty_database = not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1",
        ).fetchone()
        if catalogue_only and not empty_database:
            raise ValueError("Catalogue initialization requires a new database")
        catalogue_only = catalogue_only or origin == CATALOGUE_DATABASE_ORIGIN
        if empty_database and (desktop or catalogue_only):
            # Keep source tables and normalized authority in one retryable transaction.
            migrate_normalized_schema(
                conn, now=now, catalogue_only=catalogue_only,
                empty_source_schema=_CREATE_SOURCE_SCHEMA,
            )
            return
        conn.executescript(_CREATE_SOURCE_SCHEMA)
        cursor = conn.cursor()
        authoritative = _normalized_authoritative(conn)
        legacy_writes_allowed = not catalogue_only and not authoritative

        # Seed compatibility tariffs only before normalized cutover.
        cursor.execute("SELECT COUNT(*) as cnt FROM tariffs")
        if legacy_writes_allowed and cursor.fetchone()['cnt'] == 0:
            default_tariffs = [
                ('electricity_day', 4.32),
                ('electricity_night', 2.16),
                ('gas', 7.95689),
                ('gas_distribution', 1.848),
                ('gas_distribution_volume', 70.66),
                ('water_supply', 14.17),
                ('water_drainage', 13.22),
                ('water_subscription', 28.10),
                ('garbage', 47.06)
            ]
            cursor.executemany(
                "INSERT INTO tariffs (service_name, value) VALUES (?, ?)",
                default_tariffs
            )
        elif legacy_writes_allowed:
            # Migration: Ensure the gas distribution volume exists even if DB was already seeded
            cursor.execute("INSERT OR IGNORE INTO tariffs (service_name, value) VALUES ('gas_distribution_volume', 70.66)")

        # Seed default accounts if empty
        cursor.execute("SELECT COUNT(*) as cnt FROM accounts")
        if not (desktop and authoritative) and not catalogue_only and cursor.fetchone()['cnt'] == 0:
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

        if legacy_writes_allowed:
            for prefix in PAYMENT_PREFIXES:
                cursor.execute(f"UPDATE readings SET {prefix}_paid = 0.0 WHERE {prefix}_paid IS NULL")
                cursor.execute(f"UPDATE readings SET {prefix}_paid_status = 0 WHERE {prefix}_paid_status IS NULL")

        conn.commit()

        # Import legacy storage once, then mark normalized storage authoritative.
        migrate_normalized_schema(conn, now=now, catalogue_only=catalogue_only)


def database_origin(database=None):
    """Classify an initialized database without changing its configuration.

    Older databases intentionally have no initial-configuration marker; callers
    must treat those as existing data rather than silently applying a preset.
    """
    with get_connection(database) as conn:
        return _database_origin(conn)


def _database_origin(conn):
    table = conn.execute("""SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'normalized_state'""").fetchone()
    if not table:
        return "pre_onboarding_or_unknown"
    marker = conn.execute("""SELECT value FROM normalized_state
        WHERE key = 'database_origin'""").fetchone()
    return marker[0] if marker else "pre_onboarding_or_unknown"


def _normalized_authoritative(conn):
    table = conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'normalized_state'
    """).fetchone()
    return bool(table and conn.execute("""
        SELECT 1 FROM normalized_state
        WHERE key = 'authoritative' AND value = '1'
    """).fetchone())
