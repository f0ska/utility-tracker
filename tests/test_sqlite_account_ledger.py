import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from core.settlement import SettlementStatus


class SQLiteAccountLedgerContractTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "ledger.sqlite3"
        db.DB_PATH = self.path
        db.init_db()

        def connections():
            connection = sqlite3.connect(self.path)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        self.ledger = SQLiteAccountLedger(connections)

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_payment_resolves_account_and_updates_settlement_atomically(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-06', 'electricity', '100', NULL, '0', 0)
            """)
            conn.commit()

        self.ledger.append_payment(
            "2026-06", "electricity", Decimal("100"), "2026-07-10",
        )

        settlement = self.ledger.get("electricity")
        self.assertEqual(Decimal("0"), settlement.balance)
        self.assertEqual(
            SettlementStatus.SETTLED, settlement.periods[0].status,
        )
        self.assertEqual(
            Decimal("100"), settlement.periods[0].recorded_payments,
        )

    def test_invalid_payment_date_does_not_write_a_payment(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-06', 'electricity', '100', NULL, '0', 0)
            """)
            conn.commit()

        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            self.ledger.append_payment(
                "2026-06", "electricity", Decimal("100"), "10.07.2026",
            )

        self.assertEqual(
            Decimal("-100"), self.ledger.get("electricity").balance,
        )

    def test_skip_can_be_reversed_and_credit_is_derived(self):
        with db.get_connection() as conn:
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-05",), ("2026-06",)),
            )
            conn.executemany("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES (?, 'garbage', NULL, ?, '0', 0)
            """, (("2026-05", "0"), ("2026-06", "40")))
            conn.commit()
        self.ledger.append_payment(
            "2026-05", "garbage", Decimal("100"), "2026-06-10",
        )
        self.ledger.append_skip("2026-06", "garbage")

        self.assertEqual(
            SettlementStatus.SKIPPED,
            self.ledger.get("garbage").periods[-1].status,
        )

        self.ledger.reverse_skip(
            "2026-06", "garbage", "Помилково позначено як пропущене",
        )

        settlement = self.ledger.get("garbage")
        self.assertEqual(
            SettlementStatus.COVERED_BY_CREDIT,
            settlement.periods[-1].status,
        )
        self.assertEqual(Decimal("60"), settlement.balance)

    def test_payment_reversal_is_scoped_and_cannot_be_repeated(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-06', 'electricity', '100', NULL, '0', 0)
            """)
            conn.commit()
        self.ledger.append_payment(
            "2026-06", "electricity", Decimal("100"), "2026-07-10",
        )
        payment = self.ledger.list_payments(
            "2026-06", "electricity",
        )[0]

        with self.assertRaisesRegex(ValueError, "not found"):
            self.ledger.reverse_payment(
                "2026-06", "water", payment.id, "Не той платіж",
            )
        self.assertEqual(
            Decimal("0"), self.ledger.get("electricity").balance,
        )

        self.ledger.reverse_payment(
            "2026-06", "electricity", payment.id, "Помилкова сума",
        )
        with self.assertRaisesRegex(ValueError, "not found"):
            self.ledger.reverse_payment(
                "2026-06", "electricity", payment.id, "Повтор",
            )
        self.assertEqual(
            Decimal("-100"), self.ledger.get("electricity").balance,
        )

    def test_balance_adjustment_reversal_is_scoped_to_account(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-06', 'water', '100', NULL, '0', 0)
            """)
            conn.commit()
        self.ledger.append_adjustment(
            "water", "2026-06", Decimal("25"), "Початкова переплата",
        )
        adjustment = self.ledger.list_adjustments("water")[0]

        with self.assertRaisesRegex(ValueError, "not found"):
            self.ledger.reverse_adjustment(
                "gas", adjustment.id, "Не той рахунок",
            )
        self.assertEqual(
            Decimal("-75"), self.ledger.get("water").balance,
        )

        self.ledger.reverse_adjustment(
            "water", adjustment.id, "Уточнення балансу",
        )
        self.assertEqual(
            Decimal("-100"), self.ledger.get("water").balance,
        )


if __name__ == "__main__":
    unittest.main()
