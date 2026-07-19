import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.legacy_periods import legacy_period_utilities
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.services import BillingMode


class NormalizedWriterTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "writer.sqlite3"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def test_new_and_updated_periods_keep_read_parity(self):
        db.save_reading({
            "period": "2026-06",
            "elec_night_reading": 120,
            "elec_day_reading": 250,
            "elec_night_tariff": 2.16,
            "elec_day_tariff": 4.32,
            "elec_calculated": 259.20,
            "gas_dist_volume": 70.66,
            "gas_dist_tariff": 1.848,
            "gas_dist_calculated": 130.58,
            "water_billed": 180,
            "water_paid_status": 2,
        })
        record = db.get_reading("2026-06")
        record["water_billed"] = 181.25
        record["water_paid"] = 181.25
        record["water_paid_status"] = 1
        db.save_reading(record)

        legacy = legacy_period_utilities(db.get_reading("2026-06"), db.get_all_accounts())
        normalized = NormalizedPeriodReader().get_utilities("2026-06")

        self.assertEqual(legacy, normalized)

    def test_delete_removes_legacy_and_normalized_period_atomically(self):
        db.save_reading({"period": "2026-06", "garbage_billed": 120})

        db.delete_reading("2026-06")

        self.assertIsNone(db.get_reading("2026-06"))
        self.assertEqual((), NormalizedPeriodReader().get_utilities("2026-06"))

    def test_normalized_failure_rolls_back_legacy_write(self):
        with db.get_connection() as conn:
            conn.execute("""
                CREATE TRIGGER reject_charge BEFORE INSERT ON charges
                BEGIN SELECT RAISE(ABORT, 'normalized write failed'); END
            """)
            conn.commit()

        with self.assertRaisesRegex(sqlite3.IntegrityError, "normalized write failed"):
            db.save_reading({"period": "2026-06", "garbage_billed": 120})

        self.assertIsNone(db.get_reading("2026-06"))
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM periods WHERE period = '2026-06'"
            ).fetchone())

    def test_normalized_failure_rolls_back_legacy_delete(self):
        db.save_reading({"period": "2026-06", "garbage_billed": 120})
        with db.get_connection() as conn:
            conn.execute("""
                CREATE TRIGGER reject_period_delete BEFORE DELETE ON periods
                BEGIN SELECT RAISE(ABORT, 'normalized delete failed'); END
            """)
            conn.commit()

        with self.assertRaisesRegex(sqlite3.IntegrityError, "normalized delete failed"):
            db.delete_reading("2026-06")

        self.assertIsNotNone(db.get_reading("2026-06"))
        self.assertNotEqual((), NormalizedPeriodReader().get_utilities("2026-06"))

    def test_editing_old_period_rebuilds_tariff_transitions(self):
        db.save_reading({"period": "2026-05", "elec_day_tariff": 4.32})
        db.save_reading({"period": "2026-06", "elec_day_tariff": 5.00})
        db.save_reading({"period": "2026-05", "elec_day_tariff": 6.00})

        with db.get_connection() as conn:
            transitions = conn.execute("""
                SELECT tr.effective_from, tr.value
                FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'electricity' AND tc.key = 'day'
                ORDER BY tr.effective_from
            """).fetchall()
        self.assertEqual(
            [("2026-05", "6.0"), ("2026-06", "5.0")],
            [(row["effective_from"], row["value"]) for row in transitions],
        )

    def test_legacy_period_writes_and_deletes_preserve_custom_tariffs(self):
        catalog = SQLiteUtilityCatalog()
        heating = UtilityDefinition(
            key="heating", title="Теплопостачання",
            billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Місячна плата", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-07", Decimal("500")),),
            ),),
        )
        catalog.save(heating)

        db.save_reading({"period": "2026-07", "garbage_billed": 120})
        self.assertEqual(heating, catalog.get("heating"))

        db.delete_reading("2026-07")
        self.assertEqual(heating, catalog.get("heating"))


if __name__ == "__main__":
    unittest.main()
