import tempfile
import unittest
import sqlite3
from decimal import Decimal
from pathlib import Path

import db
from adapters.account_settlement import SQLiteAccountSettlementReader
from core.settlement import SettlementStatus


class SQLiteAccountSettlementReaderTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "settlement.sqlite3"
        db.init_db()
        self.reader = SQLiteAccountSettlementReader()

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_aggregates_account_charges_and_ignores_skipped_service(self):
        with db.get_connection() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-06",), ("2026-07",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES (?, ?, ?, ?, '0', 0)
            """, (
                ("2026-06", "gas", "80", "100"),
                ("2026-06", "gas_dist", "20", None),
                ("2026-07", "gas", "40", None),
            ))
            conn.execute("""
                INSERT INTO charge_skips(period, service_key)
                VALUES ('2026-06', 'gas_dist')
            """)
            conn.execute("""
                INSERT INTO account_payments(account_key, period, amount, paid_date)
                VALUES ('gas', '2026-06', '150', '2026-07-10')
            """)
            conn.commit()

        result = self.reader.get("gas")

        june, july = result.periods
        self.assertEqual(Decimal("80"), june.amount)
        self.assertEqual(SettlementStatus.SETTLED, june.status)
        self.assertEqual(Decimal("70"), june.balance_as_of_period)
        self.assertEqual(Decimal("40"), july.amount)
        self.assertEqual(SettlementStatus.COVERED_BY_CREDIT, july.status)
        self.assertEqual(Decimal("30"), result.balance)

    def test_legacy_paid_projection_is_not_counted_as_money(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, paid, status, paid_date)
                VALUES ('2026-06', 'electricity', '100', '999', 1, '2026-07-10')
            """)
            conn.commit()

        result = self.reader.get("electricity")

        self.assertEqual(Decimal("-100"), result.balance)
        self.assertEqual(SettlementStatus.OUTSTANDING, result.periods[0].status)

    def test_fully_skipped_account_period_does_not_change_balance(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, paid, status)
                VALUES ('2026-06', 'water', '100', '0', 0)
            """)
            conn.execute("""
                INSERT INTO charge_skips(period, service_key)
                VALUES ('2026-06', 'water')
            """)
            conn.commit()

        result = self.reader.get("water")

        self.assertEqual(SettlementStatus.SKIPPED, result.periods[0].status)
        self.assertEqual(Decimal("0"), result.balance)

    def test_outstanding_check_uses_ledger_and_excludes_current_period(self):
        with db.get_connection() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-06",), ("2026-07",)),
            )
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, paid, status)
                VALUES (?, 'electricity', '100', '100', 1)
            """, (("2026-06",), ("2026-07",)))
            conn.execute("""
                INSERT INTO account_payments(account_key, period, amount, paid_date)
                VALUES ('electricity', '2026-06', '50', '2026-07-10')
            """)
            conn.commit()

        self.assertTrue(self.reader.has_outstanding_before("2026-07"))
        self.assertFalse(self.reader.has_outstanding_before("2026-06"))

    def test_reads_charges_and_payments_in_one_snapshot(self):
        statements = []

        def connections():
            connection = sqlite3.connect(db.DB_PATH)
            connection.row_factory = sqlite3.Row
            connection.set_trace_callback(statements.append)
            return connection

        SQLiteAccountSettlementReader(connections).get("electricity")

        self.assertIn("BEGIN", statements)

    def test_provider_amount_due_snapshot_does_not_create_meter_drift_debt(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2025-12')")
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES ('2025-12', ?, ?, ?, '0', 0)
            """, (
                ("gas", "845.20", "912.30"),
                ("gas_dist", "131.40", "130.58"),
            ))
            conn.executemany("""
                INSERT INTO account_payments(
                    account_key, period, amount, source_service_key
                ) VALUES ('gas', '2025-12', ?, ?)
            """, (
                ("845.20", "gas"),
                ("130.58", "gas_dist"),
            ))
            conn.commit()

        result = self.reader.get("gas")

        self.assertEqual(Decimal("950.14"), result.periods[0].amount)
        self.assertEqual(SettlementStatus.SETTLED, result.periods[0].status)
        self.assertEqual(Decimal("0"), result.balance)

    def test_first_meter_period_falls_back_to_billed_without_calculation(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES ('2026-06', 'electricity', '0.00', '100', '0', 0)
            """)
            conn.commit()

        result = self.reader.get("electricity")

        self.assertEqual(Decimal("100"), result.periods[0].amount)
        self.assertEqual(SettlementStatus.OUTSTANDING, result.periods[0].status)


if __name__ == "__main__":
    unittest.main()
