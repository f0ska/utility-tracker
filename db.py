import sqlite3
from contextlib import contextmanager
from datetime import datetime

from db_migrations import CATALOGUE_DATABASE_ORIGIN, migrate_normalized_schema

# Deliberately lazy: importing framework-neutral composition must not select a
# GTK storage location. GTK resolves this on its first actual database use.
DB_PATH = None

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


def init_db(database=None, now: datetime | None = None, *, catalogue_only=False):
    """Initialize data structures, seeding defaults for previous-accounting databases."""
    with get_connection(database) as conn:
        origin = _database_origin(conn)
        if catalogue_only and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1",
        ).fetchone():
            raise ValueError("Catalogue initialization requires a new database")
        catalogue_only = catalogue_only or origin == CATALOGUE_DATABASE_ORIGIN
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

        legacy_writes_allowed = not catalogue_only and not _normalized_authoritative(conn)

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
        if not catalogue_only and cursor.fetchone()['cnt'] == 0:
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


def import_legacy_reading(reading_data):
    """Populate pre-cutover storage for the one-time normalized importer."""
    with get_connection() as conn:
        if _normalized_authoritative(conn):
            raise RuntimeError("Legacy importer is unavailable after normalized cutover")
        _save_reading(conn, reading_data)
        conn.commit()


def _save_reading(conn, reading_data):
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
