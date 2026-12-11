import re
from datetime import datetime, timedelta
from decimal import Decimal

from core.service_presets import BUILT_IN_PRESETS

NORMALIZED_SCHEMA_VERSION = 21

SERVICES = (
    ("electricity", "Електрика", "calculated", 0),
    ("gas", "Газ (Споживання)", "calculated", 1),
    ("gas_dist", "Газ (Розподіл)", "calculated", 2),
    ("water", "Водоканал", "calculated", 3),
    ("garbage", "Вивіз сміття", "billed_only", 4),
)

CHANNELS = (
    ("electricity", "night", "Ніч", "кВт·год", "elec_night_reading", 0),
    ("electricity", "day", "День", "кВт·год", "elec_day_reading", 1),
    ("gas", "main", "Газ", "м³", "gas_reading", 0),
    ("water", "main", "Вода", "м³", "water_reading", 0),
)

COMPONENTS = (
    ("electricity", "night", "Ніч", "metered", "night", "elec_night_tariff", 0),
    ("electricity", "day", "День", "metered", "day", "elec_day_tariff", 1),
    ("gas", "usage", "Споживання", "metered", "main", "gas_tariff", 0),
    ("gas_dist", "distribution", "Розподіл", "quantity", None, "gas_dist_tariff", 0),
    ("water", "supply", "Водопостачання", "metered", "main", "water_supply_tariff", 0),
    ("water", "drainage", "Водовідведення", "metered", "main", "water_drainage_tariff", 1),
    ("water", "subscription", "Абонплата", "fixed", None, "water_sub_tariff", 2),
    ("garbage", "monthly", "Місячна плата", "fixed", None, "garbage_tariff", 0),
)

CHARGE_PREFIXES = {
    "electricity": "elec",
    "gas": "gas",
    "gas_dist": "gas_dist",
    "water": "water",
    "garbage": "garbage",
}

CURRENT_TARIFF_KEYS = {
    ("electricity", "night"): "electricity_night",
    ("electricity", "day"): "electricity_day",
    ("gas", "usage"): "gas",
    ("gas_dist", "distribution"): "gas_distribution",
    ("water", "supply"): "water_supply",
    ("water", "drainage"): "water_drainage",
    ("water", "subscription"): "water_subscription",
    ("garbage", "monthly"): "garbage",
}

QUANTITY_FIELDS = {
    ("gas_dist", "distribution"): "gas_dist_volume",
}

def decimal_text(value):
    if value is None:
        return None
    return format(Decimal(str(value)), "f")


def default_entry_period(now: datetime | None = None):
    now = now if now is not None else datetime.now()
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


CATALOGUE_DATABASE_ORIGIN = "household_catalogue"


_CREATE_MIGRATION_VERSIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def migrate_normalized_schema(conn, now: datetime | None = None, *, catalogue_only=False, empty_source_schema=""):
    migration_now = now if now is not None else datetime.now()
    if conn.in_transaction:
        raise RuntimeError("Normalized migration requires a connection without pending changes")
    conn.execute("PRAGMA foreign_keys = ON")
    if not empty_source_schema:
        conn.execute(_CREATE_MIGRATION_VERSIONS)
    versions_exist = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'",
    ).fetchone()
    if versions_exist and conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (NORMALIZED_SCHEMA_VERSION,),
    ).fetchone():
        return

    authoritative = bool(versions_exist) and _normalized_storage_is_authoritative(conn)
    try:
        _create_schema(conn, empty_source_schema)
        _upgrade_schema(conn)
        if catalogue_only:
            conn.execute(
                "INSERT INTO normalized_state(key,value) VALUES ('database_origin',?) ON CONFLICT(key) DO NOTHING",
                (CATALOGUE_DATABASE_ORIGIN,),
            )
        elif not empty_source_schema:
            _seed_catalog(conn)
            if not authoritative:
                _import_legacy_storage_once(conn, migration_now)
                _repair_initial_tariff_period(conn, migration_now)
                _canonicalize_tariff_dates(conn)
                _verify_backfill(conn, migration_now)
            else:
                _backfill_missing_garbage_charges(conn)
                _correct_current_garbage_tariff(conn)
            _canonicalize_tariff_dates(conn)
            _backfill_payment_ledger(conn)
        conn.execute("""
            INSERT INTO normalized_state(key, value) VALUES ('authoritative', '1')
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """)
        conn.executemany(
            "INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)",
            [(version,) for version in range(1, NORMALIZED_SCHEMA_VERSION + 1)],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _create_schema(conn, empty_source_schema=""):
    conn.executescript("BEGIN IMMEDIATE;\n" + _CREATE_MIGRATION_VERSIONS + empty_source_schema + """
        CREATE TABLE IF NOT EXISTS normalized_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_readings_insert
        BEFORE INSERT ON readings
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy readings are read-only after normalized cutover'); END;
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_readings_update
        BEFORE UPDATE ON readings
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy readings are read-only after normalized cutover'); END;
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_readings_delete
        BEFORE DELETE ON readings
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy readings are read-only after normalized cutover'); END;
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_tariffs_insert
        BEFORE INSERT ON tariffs
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy tariffs are read-only after normalized cutover'); END;
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_tariffs_update
        BEFORE UPDATE ON tariffs
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy tariffs are read-only after normalized cutover'); END;
        CREATE TRIGGER IF NOT EXISTS reject_authoritative_tariffs_delete
        BEFORE DELETE ON tariffs
        WHEN EXISTS (SELECT 1 FROM normalized_state
                     WHERE key = 'authoritative' AND value = '1')
        BEGIN SELECT RAISE(ABORT, 'legacy tariffs are read-only after normalized cutover'); END;
        CREATE TABLE IF NOT EXISTS utility_services (
            key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            billing_mode TEXT NOT NULL CHECK (billing_mode IN ('calculated', 'billed_only')),
            catalog_mode TEXT NOT NULL DEFAULT 'fixed' CHECK (catalog_mode IN ('metered', 'fixed', 'billed_only')),
            obligation_basis TEXT NOT NULL DEFAULT 'billed'
                CHECK (obligation_basis IN ('calculated', 'billed')),
            account_number TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            reading_account_key TEXT NOT NULL DEFAULT '',
            reading_caption TEXT NOT NULL DEFAULT '',
            empty_description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        CREATE TABLE IF NOT EXISTS periods (
            period TEXT PRIMARY KEY CHECK (length(period) = 7 AND substr(period, 5, 1) = '-')
        );
        CREATE TABLE IF NOT EXISTS meter_channels (
            id INTEGER PRIMARY KEY,
            service_key TEXT NOT NULL REFERENCES utility_services(key) ON UPDATE CASCADE ON DELETE RESTRICT,
            key TEXT NOT NULL,
            title TEXT NOT NULL,
            unit TEXT NOT NULL,
            show_unit INTEGER NOT NULL DEFAULT 0 CHECK (show_unit IN (0, 1)),
            sort_order INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            UNIQUE(service_key, key)
        );
        CREATE TABLE IF NOT EXISTS meter_readings (
            period TEXT NOT NULL REFERENCES periods(period) ON DELETE CASCADE,
            channel_id INTEGER NOT NULL REFERENCES meter_channels(id) ON DELETE RESTRICT,
            value TEXT NOT NULL,
            PRIMARY KEY(period, channel_id)
        );
        CREATE INDEX IF NOT EXISTS idx_meter_readings_channel_period
            ON meter_readings(channel_id, period DESC);
        CREATE TABLE IF NOT EXISTS tariff_components (
            id INTEGER PRIMARY KEY,
            service_key TEXT NOT NULL REFERENCES utility_services(key) ON UPDATE CASCADE ON DELETE RESTRICT,
            key TEXT NOT NULL,
            title TEXT NOT NULL,
            charge_kind TEXT NOT NULL CHECK (charge_kind IN ('metered', 'fixed', 'quantity')),
            unit TEXT NOT NULL DEFAULT '',
            channel_id INTEGER REFERENCES meter_channels(id) ON DELETE RESTRICT,
            sort_order INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            UNIQUE(service_key, key)
        );
        CREATE TABLE IF NOT EXISTS tariff_rates (
            component_id INTEGER NOT NULL REFERENCES tariff_components(id) ON DELETE RESTRICT,
            effective_from TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY(component_id, effective_from)
        );
        CREATE TABLE IF NOT EXISTS charge_quantities (
            period TEXT NOT NULL REFERENCES periods(period) ON DELETE CASCADE,
            component_id INTEGER NOT NULL REFERENCES tariff_components(id) ON DELETE RESTRICT,
            value TEXT NOT NULL,
            PRIMARY KEY(period, component_id)
        );
        CREATE TABLE IF NOT EXISTS quantity_defaults (
            component_id INTEGER PRIMARY KEY
                REFERENCES tariff_components(id) ON DELETE RESTRICT,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS charges (
            period TEXT NOT NULL REFERENCES periods(period) ON DELETE CASCADE,
            service_key TEXT NOT NULL REFERENCES utility_services(key) ON UPDATE CASCADE ON DELETE RESTRICT,
            calculated TEXT,
            billed TEXT,
            paid TEXT,
            status INTEGER NOT NULL CHECK (status IN (0, 1, 2)),
            paid_date TEXT,
            PRIMARY KEY(period, service_key)
        );
        CREATE INDEX IF NOT EXISTS idx_charges_service_period
            ON charges(service_key, period DESC);
        CREATE TABLE IF NOT EXISTS account_payments (
            id INTEGER PRIMARY KEY,
            account_key TEXT NOT NULL,
            period TEXT NOT NULL REFERENCES periods(period) ON DELETE RESTRICT,
            amount TEXT NOT NULL,
            paid_date TEXT,
            source_period TEXT,
            source_service_key TEXT,
            UNIQUE(source_period, source_service_key)
        );
        CREATE INDEX IF NOT EXISTS idx_account_payments_account_period
            ON account_payments(account_key, period);
        CREATE TABLE IF NOT EXISTS account_payment_reversals (
            payment_id INTEGER PRIMARY KEY
                REFERENCES account_payments(id) ON DELETE RESTRICT,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS account_balance_adjustments (
            id INTEGER PRIMARY KEY,
            account_key TEXT NOT NULL,
            period TEXT NOT NULL REFERENCES periods(period) ON DELETE RESTRICT,
            amount TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_account_balance_adjustments_account_period
            ON account_balance_adjustments(account_key, period, id);
        CREATE TABLE IF NOT EXISTS account_balance_adjustment_reversals (
            adjustment_id INTEGER PRIMARY KEY
                REFERENCES account_balance_adjustments(id) ON DELETE RESTRICT,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS charge_skips (
            id INTEGER PRIMARY KEY,
            period TEXT NOT NULL,
            service_key TEXT NOT NULL,
            FOREIGN KEY(period, service_key)
                REFERENCES charges(period, service_key) ON DELETE RESTRICT
        );
        CREATE TABLE IF NOT EXISTS charge_skip_reversals (
            skip_id INTEGER PRIMARY KEY
                REFERENCES charge_skips(id) ON DELETE RESTRICT,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TRIGGER IF NOT EXISTS reject_account_payments_update
        BEFORE UPDATE ON account_payments
        BEGIN SELECT RAISE(ABORT, 'payment history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_payments_delete
        BEFORE DELETE ON account_payments
        BEGIN SELECT RAISE(ABORT, 'payment history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_payment_reversals_update
        BEFORE UPDATE ON account_payment_reversals
        BEGIN SELECT RAISE(ABORT, 'payment reversal history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_payment_reversals_delete
        BEFORE DELETE ON account_payment_reversals
        BEGIN SELECT RAISE(ABORT, 'payment reversal history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_balance_adjustments_update
        BEFORE UPDATE ON account_balance_adjustments
        BEGIN SELECT RAISE(ABORT, 'balance adjustment history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_balance_adjustments_delete
        BEFORE DELETE ON account_balance_adjustments
        BEGIN SELECT RAISE(ABORT, 'balance adjustment history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_balance_adjustment_reversals_update
        BEFORE UPDATE ON account_balance_adjustment_reversals
        BEGIN SELECT RAISE(ABORT, 'balance adjustment reversal history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_account_balance_adjustment_reversals_delete
        BEFORE DELETE ON account_balance_adjustment_reversals
        BEGIN SELECT RAISE(ABORT, 'balance adjustment reversal history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_charge_skips_update
        BEFORE UPDATE ON charge_skips
        BEGIN SELECT RAISE(ABORT, 'skip history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_charge_skips_delete
        BEFORE DELETE ON charge_skips
        BEGIN SELECT RAISE(ABORT, 'skip history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_charge_skip_reversals_update
        BEFORE UPDATE ON charge_skip_reversals
        BEGIN SELECT RAISE(ABORT, 'skip reversal history is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reject_charge_skip_reversals_delete
        BEFORE DELETE ON charge_skip_reversals
        BEGIN SELECT RAISE(ABORT, 'skip reversal history is immutable'); END;
        CREATE TABLE IF NOT EXISTS charge_lines (
            period TEXT NOT NULL,
            service_key TEXT NOT NULL,
            line_index INTEGER NOT NULL,
            component_key TEXT NOT NULL,
            title TEXT NOT NULL,
            charge_kind TEXT NOT NULL CHECK (charge_kind IN ('metered', 'fixed', 'quantity')),
            unit TEXT NOT NULL DEFAULT '',
            quantity TEXT,
            rate TEXT NOT NULL,
            amount TEXT NOT NULL,
            interval_start TEXT,
            interval_end TEXT,
            PRIMARY KEY(period, service_key, line_index),
            FOREIGN KEY(period, service_key)
                REFERENCES charges(period, service_key) ON DELETE CASCADE
        );
    """)


def _normalized_storage_is_authoritative(conn):
    table = conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'normalized_state'
    """).fetchone()
    if table and conn.execute("""
        SELECT 1 FROM normalized_state
        WHERE key = 'authoritative' AND value = '1'
    """).fetchone():
        return True
    # Version 7 enabled normalized built-in writes. Its data must win during
    # the one-time upgrade that introduces the durable marker.
    return conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 7"
    ).fetchone() is not None


def _upgrade_schema(conn):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(utility_services)")}
    if "catalog_mode" not in columns:
        conn.execute("""ALTER TABLE utility_services ADD COLUMN catalog_mode
                        TEXT NOT NULL DEFAULT 'fixed'
                        CHECK (catalog_mode IN ('metered', 'fixed', 'billed_only'))""")
        conn.execute("""
            UPDATE utility_services
            SET catalog_mode = CASE
                WHEN billing_mode = 'billed_only' THEN 'billed_only'
                WHEN EXISTS (
                    SELECT 1 FROM meter_channels mc
                    WHERE mc.service_key = utility_services.key AND mc.active = 1
                ) OR EXISTS (
                    SELECT 1 FROM tariff_components tc
                    WHERE tc.service_key = utility_services.key
                      AND tc.active = 1 AND tc.charge_kind != 'fixed'
                ) THEN 'metered'
                ELSE 'fixed'
            END
        """)
    _add_column_if_missing(conn, "utility_services", "account_key", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(
        conn, "utility_services", "reading_account_key", "TEXT NOT NULL DEFAULT ''"
    )
    _add_column_if_missing(conn, "utility_services", "reading_caption", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "utility_services", "empty_description", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(
        conn, "utility_services", "obligation_basis",
        "TEXT NOT NULL DEFAULT 'billed' CHECK (obligation_basis IN ('calculated', 'billed'))",
    )
    _add_column_if_missing(conn, "meter_channels", "show_unit", "INTEGER NOT NULL DEFAULT 0 CHECK (show_unit IN (0, 1))")
    _add_column_if_missing(conn, "tariff_components", "unit", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "charge_lines", "interval_start", "TEXT")
    _add_column_if_missing(conn, "charge_lines", "interval_end", "TEXT")
    _canonicalize_tariff_dates(conn)
    _upgrade_skip_events(conn)


def _add_column_if_missing(conn, table, column, declaration):
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def _canonicalize_tariff_dates(conn):
    """Upgrade old monthly aliases atomically, rejecting semantic collisions."""
    rows = conn.execute("SELECT component_id, effective_from, value FROM tariff_rates").fetchall()
    grouped = {}
    for row in rows:
        canonical = row["effective_from"] + "-01" if re.fullmatch(r"\d{4}-\d{2}", row["effective_from"]) else row["effective_from"]
        key = (row["component_id"], canonical)
        value = Decimal(row["value"]) if row["value"] is not None else None
        if key in grouped and grouped[key] != value:
            raise RuntimeError("Conflicting monthly and daily tariff rates")
        grouped[key] = value
    if any(row["effective_from"] != key[1] for row in rows for key in [(row["component_id"], row["effective_from"] + "-01" if re.fullmatch(r"\d{4}-\d{2}", row["effective_from"]) else row["effective_from"])]) or len(grouped) != len(rows):
        conn.execute("DELETE FROM tariff_rates")
        conn.executemany(
            "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
            [(component, effective, decimal_text(value)) for (component, effective), value in grouped.items()],
        )


def _upgrade_skip_events(conn):
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(charge_skips)")
    }
    if "id" in columns:
        _ensure_skip_event_guards(conn)
        return
    for trigger in (
        "reject_charge_skips_update",
        "reject_charge_skips_delete",
        "reject_charge_skip_reversals_update",
        "reject_charge_skip_reversals_delete",
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("ALTER TABLE charge_skip_reversals RENAME TO legacy_skip_reversals")
    conn.execute("ALTER TABLE charge_skips RENAME TO legacy_skips")
    conn.execute("""
        CREATE TABLE charge_skips (
            id INTEGER PRIMARY KEY,
            period TEXT NOT NULL,
            service_key TEXT NOT NULL,
            FOREIGN KEY(period, service_key)
                REFERENCES charges(period, service_key) ON DELETE RESTRICT
        )
    """)
    conn.execute("""
        CREATE TABLE charge_skip_reversals (
            skip_id INTEGER PRIMARY KEY
                REFERENCES charge_skips(id) ON DELETE RESTRICT,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        INSERT INTO charge_skips(period, service_key)
        SELECT period, service_key FROM legacy_skips
    """)
    conn.execute("""
        INSERT INTO charge_skip_reversals(skip_id, reason, created_at)
        SELECT skip.id, reversal.reason, reversal.created_at
        FROM legacy_skip_reversals reversal
        JOIN charge_skips skip
          ON skip.period = reversal.period
         AND skip.service_key = reversal.service_key
    """)
    conn.execute("DROP TABLE legacy_skip_reversals")
    conn.execute("DROP TABLE legacy_skips")
    _ensure_skip_event_guards(conn)


def _ensure_skip_event_guards(conn):
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_charge_skips_charge
        ON charge_skips(period, service_key, id)
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS reject_charge_skips_update
        BEFORE UPDATE ON charge_skips
        BEGIN SELECT RAISE(ABORT, 'skip history is immutable'); END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS reject_charge_skips_delete
        BEFORE DELETE ON charge_skips
        BEGIN SELECT RAISE(ABORT, 'skip history is immutable'); END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS reject_charge_skip_reversals_update
        BEFORE UPDATE ON charge_skip_reversals
        BEGIN SELECT RAISE(ABORT, 'skip reversal history is immutable'); END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS reject_charge_skip_reversals_delete
        BEFORE DELETE ON charge_skip_reversals
        BEGIN SELECT RAISE(ABORT, 'skip reversal history is immutable'); END
    """)


def _split_gas_distribution_payments(conn):
    """One-time audited-by-schema-version correction of legacy classification.

    Runtime ledger operations remain append-only. A schema migration may
    reclassify these rows because source_service_key provides unambiguous
    provenance; schema_migrations version 15 is the durable audit marker.
    """
    ambiguous_adjustment = conn.execute("""
        SELECT aba.id
        FROM account_balance_adjustments aba
        LEFT JOIN account_balance_adjustment_reversals abar
          ON abar.adjustment_id = aba.id
        WHERE aba.account_key = 'gas' AND abar.adjustment_id IS NULL
        LIMIT 1
    """).fetchone()
    if ambiguous_adjustment:
        raise RuntimeError(
            "cannot split gas accounts: active legacy gas balance adjustment "
            "must be allocated to gas or gas_dist explicitly"
        )
    conn.execute("DROP TRIGGER IF EXISTS reject_account_payments_update")
    conn.execute("""
        UPDATE account_payments
        SET account_key = 'gas_dist'
        WHERE source_service_key = 'gas_dist'
          AND account_key != 'gas_dist'
    """)
    conn.execute("""
        CREATE TRIGGER reject_account_payments_update
        BEFORE UPDATE ON account_payments
        BEGIN SELECT RAISE(ABORT, 'payment history is immutable'); END
    """)


def _seed_catalog(conn):
    accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
    conn.executemany(
        """INSERT OR IGNORE INTO utility_services
           (key, title, billing_mode, account_number, sort_order)
           VALUES (?, ?, ?, ?, ?)""",
        [(preset.key, preset.title, preset.billing_mode,
          accounts.get(preset.account_key, ""), preset.sort_order)
         for preset in BUILT_IN_PRESETS.all()],
    )
    conn.execute(
        "UPDATE utility_services SET account_key = key WHERE account_key = ''"
    )
    conn.execute("""
        UPDATE utility_services
        SET reading_account_key = account_key
        WHERE reading_account_key = ''
    """)
    for preset in BUILT_IN_PRESETS.all():
        conn.execute(
            """UPDATE utility_services
               SET account_key = ?, reading_account_key = ?,
                   reading_caption = ?, empty_description = ?,
                   account_number = ?
               WHERE key = ?""",
            (
                preset.account_key, preset.reading_account_key,
                preset.reading_caption, preset.empty_description,
                accounts.get(preset.account_key, ""), preset.key,
            ),
        )
    _split_gas_distribution_payments(conn)
    for preset in BUILT_IN_PRESETS.all():
        conn.execute(
            "UPDATE utility_services SET catalog_mode = ? WHERE key = ?",
            (preset.catalog_mode, preset.key),
        )
    for preset in BUILT_IN_PRESETS.all():
        conn.execute(
            "UPDATE utility_services SET obligation_basis = ? WHERE key = ?",
            (preset.obligation_basis, preset.key),
        )
    for preset in BUILT_IN_PRESETS.all():
        for channel in preset.channels:
            conn.execute(
                """INSERT OR IGNORE INTO meter_channels
                   (service_key, key, title, unit, sort_order) VALUES (?, ?, ?, ?, ?)""",
                (preset.key, channel.key, channel.title, channel.unit, channel.sort_order),
            )
            conn.execute(
                "UPDATE meter_channels SET show_unit = ? WHERE service_key = ? AND key = ?",
                (int(channel.show_unit), preset.key, channel.key),
            )
        for component in preset.components:
            channel_id = None
            if component.channel_key:
                channel_id = conn.execute(
                    "SELECT id FROM meter_channels WHERE service_key = ? AND key = ?",
                    (preset.key, component.channel_key),
                ).fetchone()[0]
            conn.execute(
                """INSERT OR IGNORE INTO tariff_components
                   (service_key, key, title, charge_kind, channel_id, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (preset.key, component.key, component.title, component.charge_kind,
                 channel_id, component.sort_order),
            )
            conn.execute(
                "UPDATE tariff_components SET unit = ? WHERE service_key = ? AND key = ?",
                (component.unit, preset.key, component.key),
            )
    legacy_defaults = dict(conn.execute(
        "SELECT service_name, value FROM tariffs"
    ))
    gas_distribution_volume = legacy_defaults.get("gas_distribution_volume")
    if gas_distribution_volume is not None:
        component = conn.execute("""
            SELECT id FROM tariff_components
            WHERE service_key = 'gas_dist' AND key = 'distribution'
        """).fetchone()
        conn.execute("""
            INSERT OR IGNORE INTO quantity_defaults(component_id, value)
            VALUES (?, ?)
        """, (component["id"], decimal_text(gas_distribution_volume)))


def _backfill_missing_garbage_charges(conn):
    """Restore the garbage card only for the current dashboard period."""
    conn.execute("""
        INSERT INTO charges(
            period, service_key, calculated, billed, paid, status
        )
        SELECT period, 'garbage', rate.value, NULL, '0', 0
        FROM periods
        JOIN tariff_components component
          ON component.service_key = 'garbage'
         AND component.key = 'monthly'
         AND component.active = 1
        JOIN tariff_rates rate ON rate.component_id = component.id
        WHERE period = (SELECT MAX(period) FROM periods)
          AND rate.value IS NOT NULL
          AND rate.effective_from = (
              SELECT MAX(candidate.effective_from)
              FROM tariff_rates candidate
              WHERE candidate.component_id = component.id
                AND candidate.effective_from <= periods.period || '-31'
          )
          AND EXISTS (
            SELECT 1 FROM utility_services
            WHERE key = 'garbage' AND active = 1
        )
        ON CONFLICT(period, service_key) DO UPDATE SET
            calculated = excluded.calculated
        WHERE charges.calculated IS NULL
    """)


def _correct_current_garbage_tariff(conn):
    """Replace the erroneous old default only in the active period."""
    current = conn.execute(
        "SELECT MAX(period) AS period FROM periods"
    ).fetchone()["period"]
    if current is None:
        return
    component = conn.execute("""
        SELECT id FROM tariff_components
        WHERE service_key = 'garbage' AND key = 'monthly' AND active = 1
    """).fetchone()
    if component is None:
        return
    rate = conn.execute("""
        SELECT value FROM tariff_rates
        WHERE component_id = ? AND effective_from <= ?
        ORDER BY effective_from DESC LIMIT 1
    """, (component["id"], current + "-31")).fetchone()
    if rate is None or rate["value"] is None or Decimal(rate["value"]) != Decimal("118.07"):
        return
    conn.execute("""
        INSERT INTO tariff_rates(component_id, effective_from, value)
        VALUES (?, ?, '47.06')
        ON CONFLICT(component_id, effective_from)
        DO UPDATE SET value = excluded.value
    """, (component["id"], current + "-01"))
    conn.execute("""
        UPDATE charges SET calculated = '47.06'
        WHERE period = ? AND service_key = 'garbage'
          AND (calculated IS NULL OR calculated = '118.07')
    """, (current,))
    conn.execute("""
        UPDATE charge_lines SET rate = '47.06', amount = '47.06'
        WHERE period = ? AND service_key = 'garbage'
          AND rate = '118.07' AND amount = '118.07'
    """, (current,))


def _import_legacy_storage_once(conn, now):
    legacy_rows = conn.execute("SELECT * FROM readings ORDER BY period").fetchall()
    invalid_periods = [row["period"] for row in legacy_rows if not _valid_period(row["period"])]
    if invalid_periods:
        raise RuntimeError(f"Cannot migrate invalid legacy periods: {', '.join(invalid_periods)}")
    channel_ids = {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute("SELECT id, service_key, key FROM meter_channels")
    }
    component_ids = {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute("SELECT id, service_key, key FROM tariff_components")
    }
    missing = object()
    last_rates = {}

    for row in legacy_rows:
        period = row["period"]
        conn.execute("INSERT OR IGNORE INTO periods(period) VALUES (?)", (period,))
        for service, key, _title, _unit, field, _order in CHANNELS:
            if row[field] is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO meter_readings(period, channel_id, value) VALUES (?, ?, ?)",
                    (period, channel_ids[(service, key)], decimal_text(row[field])),
                )
        for service, key, _title, _kind, _channel, field, _order in COMPONENTS:
            value = decimal_text(row[field])
            component_id = component_ids[(service, key)]
            if last_rates.get(component_id, missing) != value:
                conn.execute(
                    "INSERT OR IGNORE INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
                    (component_id, period, value),
                )
                last_rates[component_id] = value
        for component_key, field in QUANTITY_FIELDS.items():
            if row[field] is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO charge_quantities(period, component_id, value) VALUES (?, ?, ?)",
                    (period, component_ids[component_key], decimal_text(row[field])),
                )
        for service_key, prefix in CHARGE_PREFIXES.items():
            conn.execute(
                """INSERT OR IGNORE INTO charges
                   (period, service_key, calculated, billed, paid, status, paid_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    period, service_key,
                    decimal_text(row[f"{prefix}_calculated"]),
                    decimal_text(row[f"{prefix}_billed"]),
                    decimal_text(row[f"{prefix}_paid"]),
                    row[f"{prefix}_paid_status"] or 0,
                    row[f"{prefix}_paid_date"],
                ),
            )

    current_period = default_entry_period(now)
    current_tariffs = dict(conn.execute("SELECT service_name, value FROM tariffs"))
    for component_key, tariff_key in CURRENT_TARIFF_KEYS.items():
        component_id = component_ids[component_key]
        has_history = conn.execute(
            "SELECT 1 FROM tariff_rates WHERE component_id = ? LIMIT 1", (component_id,)
        ).fetchone()
        if not has_history and tariff_key in current_tariffs:
            conn.execute(
                "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
                (component_id, current_period, decimal_text(current_tariffs[tariff_key])),
            )


def _backfill_payment_ledger(conn):
    """Translate legacy charge flags into immutable financial/skip facts once."""
    conn.execute("""
        INSERT OR IGNORE INTO account_payments
            (account_key, period, amount, paid_date,
             source_period, source_service_key)
        SELECT us.account_key, c.period, c.paid, c.paid_date,
               c.period, c.service_key
        FROM charges c
        JOIN utility_services us ON us.key = c.service_key
        WHERE c.status = 1 AND c.paid IS NOT NULL
    """)
    conn.execute("""
        INSERT INTO charge_skips(period, service_key)
        SELECT charge.period, charge.service_key
        FROM charges charge
        WHERE charge.status = 2
          AND NOT EXISTS (
              SELECT 1 FROM charge_skips skip
              WHERE skip.period = charge.period
                AND skip.service_key = charge.service_key
          )
    """)


def _repair_initial_tariff_period(conn, now):
    """Repair the pre-v7 fresh-install seed that started one month too late."""
    current_period = now.strftime("%Y-%m")
    previous_period = default_entry_period(now)
    if previous_period == current_period:
        return
    for identity in CURRENT_TARIFF_KEYS:
        component = conn.execute("""
            SELECT id FROM tariff_components
            WHERE service_key = ? AND key = ?
        """, identity).fetchone()
        if not component:
            continue
        only_rate = conn.execute("""
            SELECT effective_from, value FROM tariff_rates
            WHERE component_id = ? ORDER BY effective_from
        """, (component["id"],)).fetchall()
        current_date = current_period + "-01"
        previous_date = previous_period + "-01"
        if len(only_rate) == 1 and only_rate[0]["effective_from"] in (current_period, current_date):
            conn.execute("""
                UPDATE tariff_rates SET effective_from = ?
                WHERE component_id = ? AND effective_from = ?
            """, (previous_date, component["id"], only_rate[0]["effective_from"]))


def _verify_backfill(conn, now):
    legacy_rows = conn.execute("SELECT * FROM readings ORDER BY period").fetchall()
    missing_periods = [
        row["period"] for row in legacy_rows
        if not conn.execute(
            "SELECT 1 FROM periods WHERE period = ?", (row["period"],)
        ).fetchone()
    ]
    if missing_periods:
        raise RuntimeError("Normalized period backfill count mismatch")

    channel_ids = {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute("SELECT id, service_key, key FROM meter_channels")
    }
    component_ids = {
        (row["service_key"], row["key"]): row["id"]
        for row in conn.execute("SELECT id, service_key, key FROM tariff_components")
    }
    for row in legacy_rows:
        period = row["period"]
        for service, key, _title, _unit, field, _order in CHANNELS:
            actual = conn.execute(
                "SELECT value FROM meter_readings WHERE period = ? AND channel_id = ?",
                (period, channel_ids[(service, key)]),
            ).fetchone()
            expected = decimal_text(row[field])
            if (actual["value"] if actual else None) != expected:
                raise RuntimeError(f"Normalized meter reading mismatch: {period}/{service}/{key}")

        for service_key, prefix in CHARGE_PREFIXES.items():
            actual = conn.execute(
                "SELECT * FROM charges WHERE period = ? AND service_key = ?",
                (period, service_key),
            ).fetchone()
            expected = (
                decimal_text(row[f"{prefix}_calculated"]),
                decimal_text(row[f"{prefix}_billed"]),
                decimal_text(row[f"{prefix}_paid"]),
                row[f"{prefix}_paid_status"] or 0,
                row[f"{prefix}_paid_date"],
            )
            observed = (
                actual["calculated"], actual["billed"], actual["paid"],
                actual["status"], actual["paid_date"],
            )
            if observed != expected:
                raise RuntimeError(f"Normalized charge mismatch: {period}/{service_key}")

        for component_key, field in QUANTITY_FIELDS.items():
            actual = conn.execute(
                "SELECT value FROM charge_quantities WHERE period = ? AND component_id = ?",
                (period, component_ids[component_key]),
            ).fetchone()
            expected = decimal_text(row[field])
            if (actual["value"] if actual else None) != expected:
                raise RuntimeError(f"Normalized quantity mismatch: {period}/{component_key}")

    for service, key, _title, _kind, _channel, field, _order in COMPONENTS:
        expected_rates = []
        missing = object()
        previous_value = missing
        for row in legacy_rows:
            value = decimal_text(row[field])
            if value != previous_value:
                expected_rates.append((row["period"] + "-01", value))
                previous_value = value
        if not expected_rates:
            tariff_key = CURRENT_TARIFF_KEYS[(service, key)]
            current_value = conn.execute(
                "SELECT value FROM tariffs WHERE service_name = ?", (tariff_key,)
            ).fetchone()
            if current_value:
                expected_rates.append((default_entry_period(now) + "-01", decimal_text(current_value[0])))
        actual_rates = [
            (row["effective_from"], row["value"])
            for row in conn.execute(
                "SELECT effective_from, value FROM tariff_rates WHERE component_id = ? ORDER BY effective_from",
                (component_ids[(service, key)],),
            )
        ]
        if actual_rates != expected_rates:
            raise RuntimeError(f"Normalized tariff history mismatch: {service}/{key}")


def _valid_period(period):
    return bool(re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period or ""))
