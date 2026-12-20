"""Inspect SQLite schema and resolve supported migration signatures."""
import sqlite3
import tempfile
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import db
import db_households
import db_metering
from adapters.household_migration.rows import quote_identifier
from core.household_migration.families import (
    HOUSEHOLD_ARCHIVE_TABLE,
    METER_INSTALLATION_FAMILIES,
    MIGRATION_FAMILIES,
    OPTIONAL_TARGET_FAMILIES,
    PROVIDER_AVAILABILITY_FAMILIES,
    SOURCE_FAMILIES,
    TARGET_FAMILIES,
    UTILITY_CONFIGURATION_FAMILIES,
)
from core.household_migration.records import SchemaSignature


def read_schema(conn, name):
    columns = tuple((str(r[1]), str(r[2]), int(r[3]), r[4], int(r[5])) for r in conn.execute(f'PRAGMA table_info({quote_identifier(name)})'))
    foreign = tuple(tuple(r)[2:] for r in conn.execute(f'PRAGMA foreign_key_list({quote_identifier(name)})'))
    indexes = tuple(r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name", (name,)))
    guards = tuple(r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? ORDER BY name", (name,)))
    definition = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()[0]
    return SchemaSignature(columns, foreign, indexes, guards, definition)


@lru_cache(maxsize=1)
def supported_schema():
    # Ask the authoritative schema owners, independently of the observed input.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'supported.sqlite3'
        db.init_db(path)
        with sqlite3.connect(path) as reference:
            db_metering.initialize(reference)
            db_households.initialize(reference)
            return tuple((name, read_schema(reference, name)) for name in SOURCE_FAMILIES + TARGET_FAMILIES + MIGRATION_FAMILIES + UTILITY_CONFIGURATION_FAMILIES + PROVIDER_AVAILABILITY_FAMILIES + (HOUSEHOLD_ARCHIVE_TABLE, *OPTIONAL_TARGET_FAMILIES))


@lru_cache(maxsize=1)
def supported_upgraded_services_schema():
    # Historical ten-column owner definition, followed by the exact supported
    # append operations. Never derive this allowlist from the observed source.
    reference = sqlite3.connect(':memory:')
    try:
        reference.execute("""CREATE TABLE utility_services (
            key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            billing_mode TEXT NOT NULL CHECK (billing_mode IN ('calculated', 'billed_only')),
            catalog_mode TEXT NOT NULL DEFAULT 'fixed' CHECK (catalog_mode IN ('metered', 'fixed', 'billed_only')),
            account_number TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            reading_caption TEXT NOT NULL DEFAULT '',
            empty_description TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        )""")
        reference.execute("ALTER TABLE utility_services ADD COLUMN obligation_basis TEXT NOT NULL DEFAULT 'billed' CHECK (obligation_basis IN ('calculated', 'billed'))")
        reference.execute("ALTER TABLE utility_services ADD COLUMN reading_account_key TEXT NOT NULL DEFAULT ''")
        historical = read_schema(reference, 'utility_services')
    finally:
        reference.close()
    fresh = dict(supported_schema())['utility_services']
    return replace(fresh, columns=historical.columns, table_definition=historical.table_definition)


@lru_cache(maxsize=1)
def supported_original_manual_binding_schema():
    name = METER_INSTALLATION_FAMILIES[1]
    fresh = dict(supported_schema())[name]
    return replace(
        fresh,
        columns=tuple(column for column in fresh.columns if column[0] != 'displaced_sources'),
        table_definition=db_households._MANUAL_METER_BINDING_SCHEMA_WITHOUT_DISPLACED,
    )


def select_supported_schema(tables):
    upgraded = supported_upgraded_services_schema()
    historical = {
        'utility_services': upgraded,
        METER_INSTALLATION_FAMILIES[1]: supported_original_manual_binding_schema(),
    }
    selected = {
        table.name: historical[table.name] for table in tables
        if table.name in historical and table.schema == historical[table.name]
    }
    return tuple((name, selected.get(name, schema)) for name, schema in supported_schema())
