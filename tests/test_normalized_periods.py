import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import db
from adapters.normalized_periods import NormalizedPeriodReader
from application.household_storage import HouseholdPeriodDetails
from core.period_workflow import (
    CalculationDetailsStatus,
    validate_period,
)


def insert_source_reading(values):
    """Insert a synthetic row into the pre-normalized source schema."""
    columns = ', '.join(values)
    placeholders = ', '.join('?' for _ in values)
    with db.get_connection() as conn:
        conn.execute(f'INSERT INTO readings ({columns}) VALUES ({placeholders})', tuple(values.values()))
        conn.commit()


class SourcePeriodFixtureReader(NormalizedPeriodReader):
    """Assemble test comparisons from the source tables and retained projections."""

    def get_utilities(self, period):
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            services = conn.execute("""
                SELECT s.*, c.calculated, c.billed
                FROM utility_services s
                JOIN charges c ON c.service_key = s.key AND c.period = ?
                ORDER BY s.sort_order
            """, (period,)).fetchall()
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return tuple(self._project(conn, period, row, accounts) for row in services)

    def get_period_details(self, period):
        validate_period(period)
        with self.connection_factory() as conn:
            conn.execute("BEGIN")
            accounts = dict(conn.execute("SELECT service_name, account_number FROM accounts"))
            return self._period_details(conn, period, accounts)

    def list_periods(self):
        """Return periods with charges, newest first."""
        with self.connection_factory() as conn:
            return tuple(row["period"] for row in conn.execute("""
                SELECT DISTINCT p.period
                FROM periods p
                JOIN charges c ON c.period = p.period
                ORDER BY p.period DESC
            """))

    def _period_details(self, conn, period, accounts):
        services = conn.execute("""
            SELECT s.*, c.calculated, c.billed
            FROM utility_services s
            JOIN charges c ON c.service_key = s.key AND c.period = ?
            ORDER BY s.sort_order
        """, (period,)).fetchall()
        if not services:
            return None
        utilities = tuple(
            self._details(conn, period, service, accounts) for service in services
        )
        billed_values = [
            utility.billed for utility in utilities if utility.billed is not None
        ]
        return HouseholdPeriodDetails(
            period=period,
            utilities=cast(Any, utilities),
            calculated_total=sum(
                (utility.calculated or Decimal("0") for utility in utilities),
                Decimal("0"),
            ),
            billed_total=sum(billed_values, Decimal("0")) if billed_values else None,
            household_id="", household_name="",
        )

def update_account(key, value):
    with db.get_connection() as conn:
        conn.execute("""
            INSERT INTO accounts(service_name, account_number) VALUES (?, ?)
            ON CONFLICT(service_name) DO UPDATE SET account_number = excluded.account_number
        """, (key, value))
        conn.commit()


class NormalizedPeriodReaderTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "projection.sqlite3"
        with patch("db.migrate_normalized_schema"):
            db.init_db()

        update_account("electricity", "E-1")
        update_account("gas", "G-1")
        update_account("water", "W-1")
        update_account("garbage", "M-1")
        insert_source_reading({
            "period": "2026-06",
            "elec_night_reading": 120,
            "elec_day_reading": 250,
            "elec_night_tariff": 2.16,
            "elec_day_tariff": 4.32,
            "elec_calculated": 259.20,
            "elec_billed": 260.10,
            "elec_paid": 259.20,
            "elec_paid_status": 1,
            "gas_reading": 105.5,
            "gas_tariff": 7.95689,
            "gas_calculated": 43.76,
            "gas_billed": None,
            "gas_paid": 0,
            "gas_paid_status": 0,
            "gas_dist_volume": 70.66,
            "gas_dist_tariff": 1.848,
            "gas_dist_calculated": 130.58,
            "gas_dist_billed": 131,
            "gas_dist_paid": 0,
            "gas_dist_paid_status": 2,
            "water_reading": 105.5,
            "water_supply_tariff": 14.17,
            "water_drainage_tariff": 13.22,
            "water_sub_tariff": 28.10,
            "water_calculated": 178.75,
            "water_billed": 180,
            "water_paid": 0,
            "water_paid_status": 0,
            "garbage_tariff": 118.07,
            "garbage_calculated": 118.07,
            "garbage_billed": 120,
            "garbage_paid": 120,
            "garbage_paid_status": 1,
        })
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def test_normalized_projection_contains_imported_services(self):
        normalized = SourcePeriodFixtureReader().get_utilities("2026-06")
        self.assertEqual(
            ["electricity", "gas", "gas_dist", "water", "garbage"],
            [utility.key for utility in normalized],
        )

    def test_unknown_period_returns_no_utilities(self):
        self.assertEqual((), SourcePeriodFixtureReader().get_utilities("2099-01"))
        self.assertIsNone(
            SourcePeriodFixtureReader().get_utility_details("2099-01", "electricity")
        )

    def test_legacy_charge_details_report_snapshot_as_unavailable(self):
        details = SourcePeriodFixtureReader().get_utility_details(
            "2026-06", "electricity"
        )

        assert details is not None
        self.assertEqual("2026-06", details.period)
        self.assertEqual("electricity", details.service_key)
        self.assertEqual("Електрика", details.title)
        self.assertEqual("E-1", details.account_number)
        self.assertEqual(["night", "day"], [item.channel_key for item in details.readings])
        self.assertEqual(("night", "day"), details.active_channel_keys)
        self.assertEqual(["120.0", "250.0"], [str(item.value) for item in details.readings])
        self.assertEqual((), details.lines)
        self.assertEqual(
            CalculationDetailsStatus.UNAVAILABLE_LEGACY,
            details.calculation_details,
        )
        self.assertEqual("259.2", str(details.calculated))
        self.assertEqual("260.1", str(details.billed))

    def test_sparse_readings_and_later_account_edits_project_normally(self):
        update_account("gas", "G-NEW")
        with db.get_connection() as conn:
            conn.execute("DELETE FROM meter_readings WHERE period = '2026-06'")
            conn.execute("DELETE FROM charge_quantities WHERE period = '2026-06'")
            conn.commit()

        normalized = SourcePeriodFixtureReader().get_utilities("2026-06")
        gas = next(item for item in normalized if item.key == "gas")
        self.assertEqual("G-NEW", gas.account_number)

    def test_billed_only_catalog_entry_projects_without_reader_changes(self):
        update_account("heating", "H-1")
        with db.get_connection() as conn:
            conn.execute("""
                INSERT INTO utility_services
                    (key, title, billing_mode, catalog_mode, account_key, reading_caption,
                     empty_description, sort_order, active)
                VALUES ('heating', 'Теплопостачання', 'billed_only', 'billed_only', 'heating',
                        '', 'Сума з платіжки', 5, 1)
            """)
            conn.execute("""
                INSERT INTO charges(period, service_key, calculated, billed, paid, status)
                VALUES ('2026-06', 'heating', NULL, '945.30', '0', 0)
            """)
            conn.commit()

        heating = SourcePeriodFixtureReader().get_utilities("2026-06")[-1]

        self.assertEqual("heating", heating.key)
        self.assertEqual("Теплопостачання", heating.title)
        self.assertEqual("Сума з платіжки", heating.description)
        self.assertEqual("H-1", heating.account_number)
        self.assertEqual("945.30", str(heating.billed))

    def test_inactive_quantity_component_is_not_projected(self):
        with db.get_connection() as conn:
            conn.execute("""
                UPDATE tariff_components SET active = 0
                WHERE service_key = 'gas_dist' AND key = 'distribution'
            """)
            conn.commit()

        gas_dist = {
            item.key: item for item in SourcePeriodFixtureReader().get_utilities("2026-06")
        }["gas_dist"]

        self.assertEqual("Обсяг:", gas_dist.description)


if __name__ == "__main__":
    unittest.main()
