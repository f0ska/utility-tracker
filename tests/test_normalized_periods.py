import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import db
from adapters.legacy_periods import legacy_period_utilities
from adapters.normalized_periods import NormalizedPeriodReader
from core.period_workflow import CalculationDetailsStatus
from core.reminders import ReminderKind


class NormalizedPeriodReaderTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "projection.sqlite3"
        with patch("db.migrate_normalized_schema"):
            db.init_db()

        db.update_account("electricity", "E-1")
        db.update_account("gas", "G-1")
        db.update_account("water", "W-1")
        db.update_account("garbage", "M-1")
        db.save_reading({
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

    def test_normalized_projection_matches_legacy_projection(self):
        legacy = legacy_period_utilities(
            db.get_reading("2026-06"), db.get_all_accounts()
        )

        normalized = NormalizedPeriodReader().get_utilities("2026-06")

        self.assertEqual(legacy, normalized)

    def test_unknown_period_returns_no_utilities(self):
        self.assertEqual((), NormalizedPeriodReader().get_utilities("2099-01"))
        self.assertIsNone(
            NormalizedPeriodReader().get_utility_details("2099-01", "electricity")
        )

    def test_legacy_charge_details_report_snapshot_as_unavailable(self):
        details = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )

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
        self.assertEqual("259.2", str(details.paid))

    def test_period_details_collect_utilities_and_totals(self):
        details = NormalizedPeriodReader().get_period_details("2026-06")

        self.assertEqual("2026-06", details.period)
        self.assertEqual(
            ["electricity", "gas", "gas_dist", "water", "garbage"],
            [utility.service_key for utility in details.utilities],
        )
        self.assertEqual("730.36", str(details.calculated_total))
        self.assertEqual("691.1", str(details.billed_total))
        self.assertEqual("379.2", str(details.paid_total))
        self.assertEqual((), details.utilities[0].lines)
        self.assertEqual(
            CalculationDetailsStatus.UNAVAILABLE_LEGACY,
            details.utilities[0].calculation_details,
        )

    def test_unknown_period_has_no_period_details(self):
        self.assertIsNone(NormalizedPeriodReader().get_period_details("2099-01"))

    def test_period_history_is_newest_first_and_includes_custom_utilities(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO utility_services
                    (key, title, billing_mode, catalog_mode, account_key,
                     reading_caption, empty_description, sort_order, active)
                VALUES ('heating', 'Теплопостачання', 'billed_only',
                        'billed_only', 'heating', '', 'Сума з платіжки', 5, 1)
            """)
            conn.execute("""
                INSERT INTO charges(period, service_key, calculated, billed, paid, status)
                VALUES ('2026-07', 'heating', NULL, '945.30', '945.30', 1)
            """)
            conn.commit()

        history = NormalizedPeriodReader().list_period_details()

        self.assertEqual(["2026-07", "2026-06"], [item.period for item in history])
        self.assertEqual(["heating"], [
            utility.service_key for utility in history[0].utilities
        ])
        self.assertEqual("945.30", str(history[0].paid_total))

    def test_period_list_ignores_empty_period_rows(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.commit()

        self.assertEqual(("2026-06",), NormalizedPeriodReader().list_periods())

    def test_period_history_can_be_limited_to_inclusive_range(self):
        db.save_reading({"period": "2026-05", "garbage_billed": 100})
        db.save_reading({"period": "2026-07", "garbage_billed": 120})

        history = NormalizedPeriodReader().list_period_details(
            "2026-06", "2026-07"
        )

        self.assertEqual(["2026-07", "2026-06"], [item.period for item in history])

    def test_reminders_use_active_meter_channels_and_normalized_debts(self):
        with db.get_connection() as conn:
            conn.execute("""
                DELETE FROM meter_readings
                WHERE period = '2026-06' AND channel_id = (
                    SELECT id FROM meter_channels
                    WHERE service_key = 'gas' AND key = 'main'
                )
            """)
            conn.commit()

        reminders = NormalizedPeriodReader().get_reminders(
            datetime(2026, 7, 16)
        )

        self.assertEqual(
            [ReminderKind.READINGS_MISSING, ReminderKind.PAYMENT_DUE],
            [reminder.kind for reminder in reminders],
        )
        self.assertIn("Газ", reminders[0].message)
        self.assertNotIn("Електрика", reminders[0].message)

    def test_payment_reminder_ignores_current_and_future_unpaid_charges(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE charges SET status = 1 WHERE period = '2026-06'")
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO charges(period, service_key, calculated, billed, paid, status)
                VALUES ('2026-07', 'garbage', '118.07', NULL, '0', 0)
            """)
            conn.commit()

        reminders = NormalizedPeriodReader().get_reminders(
            datetime(2026, 7, 20)
        )

        self.assertNotIn(
            ReminderKind.PAYMENT_DUE,
            [reminder.kind for reminder in reminders],
        )

    def test_payment_reminder_starts_on_fifteenth(self):
        reader = NormalizedPeriodReader()

        before_deadline = reader.get_reminders(datetime(2026, 7, 14))
        on_deadline = reader.get_reminders(datetime(2026, 7, 15))

        self.assertNotIn(
            ReminderKind.PAYMENT_DUE,
            [reminder.kind for reminder in before_deadline],
        )
        self.assertIn(
            ReminderKind.PAYMENT_DUE,
            [reminder.kind for reminder in on_deadline],
        )

    def test_january_reading_reminder_uses_previous_december(self):
        reminders = NormalizedPeriodReader().get_reminders(
            datetime(2026, 1, 15)
        )

        readings_reminder = next(
            reminder for reminder in reminders
            if reminder.kind is ReminderKind.READINGS_MISSING
        )
        self.assertIn("2025-12", readings_reminder.message)

    def test_sparse_readings_and_later_account_edits_keep_parity(self):
        db.update_account("gas", "G-NEW")
        with db.get_connection() as conn:
            conn.execute("DELETE FROM meter_readings WHERE period = '2026-06'")
            conn.execute("DELETE FROM charge_quantities WHERE period = '2026-06'")
            conn.execute("UPDATE readings SET elec_night_reading = NULL, elec_day_reading = NULL, gas_reading = NULL, gas_dist_volume = NULL, water_reading = NULL WHERE period = '2026-06'")
            conn.commit()

        legacy = legacy_period_utilities(db.get_reading("2026-06"), db.get_all_accounts())
        normalized = NormalizedPeriodReader().get_utilities("2026-06")

        self.assertEqual(legacy, normalized)

    def test_billed_only_catalog_entry_projects_without_reader_changes(self):
        db.update_account("heating", "H-1")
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

        heating = NormalizedPeriodReader().get_utilities("2026-06")[-1]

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
            item.key: item for item in NormalizedPeriodReader().get_utilities("2026-06")
        }["gas_dist"]

        self.assertEqual("Обсяг:", gas_dist.description)


if __name__ == "__main__":
    unittest.main()
