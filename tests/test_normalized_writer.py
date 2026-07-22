import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.legacy_periods import legacy_period_utilities
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_repository import SQLiteUtilityRepository
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.period_workflow import BilledUpdate, PaymentUpdate, UtilityPeriodInput
from core.services import BillingMode, PaymentStatus
from models import UtilityService


class NormalizedWriterTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "writer.sqlite3"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def test_legacy_resave_cannot_overwrite_normalized_charge_state(self):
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

        water = NormalizedPeriodReader().get_utility_details("2026-06", "water")

        self.assertEqual(Decimal("180.0"), water.billed)
        self.assertEqual(Decimal("0"), water.paid)
        self.assertEqual(2, water.payment_status)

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

    def test_legacy_period_edits_do_not_rebuild_authoritative_tariffs(self):
        with db.get_connection() as conn:
            before = conn.execute("""
                SELECT tr.effective_from, tr.value
                FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'electricity' AND tc.key = 'day'
                ORDER BY tr.effective_from
            """).fetchall()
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
            [(row["effective_from"], row["value"]) for row in before],
            [(row["effective_from"], row["value"]) for row in transitions],
        )

    def test_readings_only_update_does_not_write_tariff_or_financial_columns(self):
        db.save_reading({
            "period": "2026-06", "gas_reading": 100,
            "gas_tariff": 7.95, "gas_calculated": 10,
            "gas_billed": 11, "gas_paid": 11, "gas_paid_status": 1,
        })

        db.save_reading({
            "period": "2026-06", "gas_reading": 101,
            "gas_calculated": 7.95,
        }, snapshot_lines=True)

        record = db.get_reading("2026-06")
        self.assertEqual(7.95, record["gas_tariff"])
        self.assertEqual(11.0, record["gas_billed"])
        self.assertEqual(11.0, record["gas_paid"])
        self.assertEqual(1, record["gas_paid_status"])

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

    def test_authoritative_legacy_workflow_creates_reconciled_snapshots(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)

        reader = NormalizedPeriodReader()
        period = reader.get_period_details("2026-06")
        by_key = {utility.service_key: utility for utility in period.utilities}

        for service_key in ("electricity", "gas", "gas_dist", "water"):
            utility = by_key[service_key]
            self.assertEqual(
                utility.calculated,
                sum((line.amount for line in utility.lines), Decimal("0")),
            )
        self.assertEqual(
            ["night", "day"],
            [line.component_key for line in by_key["electricity"].lines],
        )
        self.assertEqual(
            ["supply", "drainage", "subscription"],
            [line.component_key for line in by_key["water"].lines],
        )

    def test_payment_only_legacy_resave_preserves_snapshots(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)
        before = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        ).lines

        record = db.get_reading("2026-06")
        record["elec_paid"] = record["elec_calculated"]
        record["elec_paid_status"] = 1
        record["elec_paid_date"] = "2026-06-10"
        db.save_reading(record)

        after = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )
        self.assertEqual(before, after.lines)
        self.assertEqual(Decimal("0"), after.paid)
        self.assertEqual(0, after.payment_status)

    def test_charge_line_failure_rolls_back_authoritative_legacy_save(self):
        with db.get_connection() as conn:
            conn.execute("""
                CREATE TRIGGER reject_charge_line BEFORE INSERT ON charge_lines
                BEGIN SELECT RAISE(ABORT, 'charge line write failed'); END
            """)
            conn.commit()

        service = UtilityService(SQLiteUtilityRepository())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "charge line write failed"):
            service.register_readings("2026-06", 110, 55, 23, 34, 70)

        self.assertIsNone(db.get_reading("2026-06"))
        self.assertIsNone(NormalizedPeriodReader().get_period_details("2026-06"))

    def test_tariff_recalculation_replaces_legacy_snapshot_rates(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)
        SQLiteNormalizedPeriodWorkflow().update_charges(
            "2026-06",
            billed_updates=(BilledUpdate("gas", Decimal("25.25")),),
            payments=(PaymentUpdate(
                "gas", Decimal("25.25"), PaymentStatus.PAID,
                "2026-07-15",
            ),),
        )

        service.update_single_tariff_and_recalculate(
            "electricity_day", 5.0, recalculate_unpaid=True
        )

        details = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )
        by_key = {line.component_key: line for line in details.lines}
        self.assertEqual(Decimal("5.0"), by_key["day"].rate)
        self.assertEqual(Decimal("50.00"), by_key["day"].amount)
        self.assertEqual(details.calculated, sum(
            (line.amount for line in details.lines), Decimal("0")
        ))
        gas = NormalizedPeriodReader().get_utility_details("2026-06", "gas")
        self.assertEqual(Decimal("25.25"), gas.billed)
        self.assertEqual(Decimal("25.25"), gas.paid)
        self.assertEqual(PaymentStatus.PAID, gas.payment_status)

    def test_tariff_recalculation_skips_normalized_paid_utility(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)
        workflow = SQLiteNormalizedPeriodWorkflow()
        workflow.record_payments("2026-06", (PaymentUpdate(
            "electricity", Decimal("64.80"), PaymentStatus.PAID, "2026-07-15"
        ),))
        before = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )

        service.update_single_tariff_and_recalculate(
            "electricity_day", 5.0, recalculate_unpaid=True
        )

        after = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )
        self.assertEqual(before.calculated, after.calculated)
        self.assertEqual(before.lines, after.lines)
        self.assertEqual(PaymentStatus.PAID, after.payment_status)

    def test_tariff_and_multi_period_recalculation_roll_back_together(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)
        reader = NormalizedPeriodReader()
        before_may = reader.get_utility_details("2026-05", "electricity")
        before_june = reader.get_utility_details("2026-06", "electricity")
        with db.get_connection() as conn:
            conn.execute("""
                CREATE TRIGGER reject_second_period_line
                BEFORE INSERT ON charge_lines
                WHEN NEW.period = '2026-06'
                BEGIN SELECT RAISE(ABORT, 'second period failed'); END
            """)
            conn.commit()

        with self.assertRaisesRegex(sqlite3.IntegrityError, "second period failed"):
            service.update_tariffs_and_recalculate({
                "electricity_day": 5.0,
                "electricity_night": 2.5,
            }, recalculate_unpaid=True)

        self.assertEqual(4.32, db.get_all_tariffs()["electricity_day"])
        self.assertEqual(2.16, db.get_all_tariffs()["electricity_night"])
        self.assertEqual(
            before_may,
            reader.get_utility_details("2026-05", "electricity"),
        )
        self.assertEqual(
            before_june,
            reader.get_utility_details("2026-06", "electricity"),
        )

    def test_authoritative_legacy_save_preserves_custom_charge_lines(self):
        catalog = SQLiteUtilityCatalog()
        catalog.save(UtilityDefinition(
            key="hoa", title="ОСББ", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Місячна плата", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("500")),),
            ),),
        ))
        SQLiteNormalizedPeriodWorkflow().save(
            "2026-06", (UtilityPeriodInput("hoa"),)
        )
        before = NormalizedPeriodReader().get_utility_details(
            "2026-06", "hoa"
        ).lines

        UtilityService(SQLiteUtilityRepository()).register_readings(
            "2026-06", 110, 55, 23, 34, 70
        )

        after = NormalizedPeriodReader().get_utility_details(
            "2026-06", "hoa"
        ).lines
        self.assertEqual(before, after)

    def test_authoritative_legacy_edit_rejects_stale_later_calculation(self):
        service = UtilityService(SQLiteUtilityRepository())
        service.register_readings("2026-05", 100, 50, 20, 30, 70)
        service.register_readings("2026-06", 110, 55, 23, 34, 70)

        with self.assertRaisesRegex(ValueError, "later history"):
            service.register_readings("2026-05", 101, 50, 20, 30, 70)

        self.assertEqual(100.0, db.get_reading("2026-05")["elec_day_reading"])


if __name__ == "__main__":
    unittest.main()
