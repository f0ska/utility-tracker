import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from core.settlement import SettlementStatus


class SQLiteAccountLedgerProjectionTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "settlement.sqlite3"
        db.init_db()
        self.ledger = SQLiteAccountLedger()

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

        result = self.ledger.get("gas")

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

        result = self.ledger.get("electricity")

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

        result = self.ledger.get("water")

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

        self.assertTrue(self.ledger.has_outstanding_before("2026-07"))
        self.assertFalse(self.ledger.has_outstanding_before("2026-06"))

    def test_reads_charges_and_payments_in_one_snapshot(self):
        statements = []

        def connections():
            connection = sqlite3.connect(db.DB_PATH)
            connection.row_factory = sqlite3.Row
            connection.set_trace_callback(statements.append)
            return connection

        SQLiteAccountLedger(connections).get("electricity")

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
                ) VALUES (?, '2025-12', ?, ?)
            """, (
                ("gas", "845.20", "gas"),
                ("gas_dist", "130.58", "gas_dist"),
            ))
            conn.commit()

        result = self.ledger.get("gas")

        self.assertEqual(Decimal("845.20"), result.periods[0].amount)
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
            conn.execute("""
                INSERT INTO account_payments(account_key, period, amount, paid_date)
                VALUES ('electricity', '2026-06', '0', '2026-06-10')
            """)
            conn.commit()

        result = self.ledger.get("electricity")

        self.assertEqual(Decimal("100"), result.periods[0].amount)
        self.assertEqual(SettlementStatus.OUTSTANDING, result.periods[0].status)

    def test_shared_account_uses_mixed_totals_with_missing_alternates(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-08')")
            conn.execute("""
                UPDATE utility_services SET account_key = 'shared'
                WHERE key IN ('water', 'garbage')
            """)
            conn.executemany("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES ('2026-08', ?, ?, ?, '0', 0)
            """, (
                ('water', '456.14', '456.12'),
                ('garbage', None, '50.00'),
            ))
            conn.execute("""
                INSERT INTO account_payments(account_key, period, amount, paid_date)
                VALUES ('shared', '2026-08', '506.12', '2026-08-10')
            """)
            conn.commit()

        result = self.ledger.get('shared')

        august = result.periods[0]
        self.assertEqual(Decimal('506.14'), august.amount)
        self.assertEqual(Decimal('506.12'), august.payments)
        self.assertEqual(SettlementStatus.SETTLED, august.status)
        self.assertEqual(Decimal('0'), result.balance)

    def test_payment_reversal_reprojects_the_remaining_active_facts(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-08')")
            conn.execute("""
                INSERT INTO charges
                    (period, service_key, calculated, billed, paid, status)
                VALUES ('2026-08', 'water', '456.14', '456.12', '0', 0)
            """)
            conn.commit()

        self.ledger.append_payment('2026-08', 'water', '456.12', '2026-08-10')
        self.assertEqual(Decimal('0'), self.ledger.get('water').balance)

        payment = self.ledger.list_payments('2026-08', 'water')[0]
        self.ledger.reverse_payment('2026-08', 'water', payment.id, 'correction')
        reversed_result = self.ledger.get('water')
        self.assertEqual(SettlementStatus.OUTSTANDING, reversed_result.periods[0].status)
        self.assertEqual(Decimal('-456.14'), reversed_result.balance)

        self.ledger.append_payment('2026-08', 'water', '456.14', '2026-08-11')
        restored_result = self.ledger.get('water')
        self.assertEqual(SettlementStatus.SETTLED, restored_result.periods[0].status)
        self.assertEqual(Decimal('0'), restored_result.balance)


if __name__ == "__main__":
    unittest.main()
