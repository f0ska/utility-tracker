import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import db
from adapters.sqlite_account_ledger import read_source_account_ledger
from db_migrations import default_entry_period, migrate_normalized_schema
from tests.test_normalized_periods import insert_source_reading


class NormalizedMigrationTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "migration.sqlite3"
        # Create the exact legacy schema without running the new migration.
        with patch("db.migrate_normalized_schema"):
            db.init_db()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def _prepare_legacy_history(self):
        base = {
            "elec_day_reading": 100,
            "elec_night_reading": 50,
            "elec_day_tariff": 4.32,
            "elec_night_tariff": 2.16,
            "gas_reading": None,
            "gas_tariff": 7.95689,
            "gas_dist_volume": 70.66,
            "gas_dist_tariff": 1.848,
            "water_reading": 20,
            "water_supply_tariff": 14.17,
            "water_drainage_tariff": 13.22,
            "water_sub_tariff": 28.10,
            "garbage_tariff": 118.07,
            "water_paid_status": 2,
            "water_paid": 0,
        }
        insert_source_reading(dict(base, period="2026-05", water_billed=None))
        insert_source_reading(dict(base, period="2026-06", elec_day_reading=120))

        # Open the populated legacy database with the new application version.
        db.init_db()

    def test_backfill_preserves_history_nulls_statuses_and_decimal_text(self):
        self._prepare_legacy_history()

        with db.get_connection() as conn:
            self.assertEqual(2, conn.execute("SELECT COUNT(*) FROM periods").fetchone()[0])
            self.assertEqual(10, conn.execute("SELECT COUNT(*) FROM charges").fetchone()[0])
            self.assertEqual(6, conn.execute("SELECT COUNT(*) FROM meter_readings").fetchone()[0])

            water = conn.execute(
                "SELECT billed, status FROM charges WHERE period = '2026-05' AND service_key = 'water'"
            ).fetchone()
            self.assertIsNone(water["billed"])
            self.assertEqual(2, water["status"])

            day_rate = conn.execute("""
                SELECT tr.value FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'electricity' AND tc.key = 'day'
            """).fetchall()
            self.assertEqual(["4.32"], [row["value"] for row in day_rate])
            garbage_mode = conn.execute(
                "SELECT billing_mode FROM utility_services WHERE key = 'garbage'"
            ).fetchone()[0]
            self.assertEqual("billed_only", garbage_mode)

    def test_migration_is_idempotent(self):
        self._prepare_legacy_history()

        with db.get_connection() as conn:
            migrate_normalized_schema(conn)
            migrate_normalized_schema(conn)
            self.assertEqual(1, conn.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version = 5"
            ).fetchone()[0])
            self.assertEqual(10, conn.execute("SELECT COUNT(*) FROM charges").fetchone()[0])

    def test_version_nineteen_backfills_and_corrects_current_garbage_charge(self):
        current_period = default_entry_period()
        year, _month = map(int, current_period.split("-"))
        historical_period = f"{year - 1:04d}-12"
        db.init_db()
        with db.get_connection() as conn:
            conn.executemany("INSERT INTO periods(period) VALUES (?)", (
                (historical_period,), (current_period,),
            ))
            conn.executemany("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES (?, 'electricity', '10', NULL, '0', 0)
            """, ((historical_period,), (current_period,)))
            conn.execute("""
                UPDATE utility_services
                SET billing_mode = 'billed_only', catalog_mode = 'billed_only',
                    obligation_basis = 'billed'
                WHERE key = 'garbage'
            """)
            conn.execute("""
                UPDATE tariff_rates SET value = '118.07'
                WHERE component_id = (
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                )
                  AND effective_from = ?
            """, (current_period,))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 19")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            garbage = conn.execute("""
                SELECT calculated, billed FROM charges
                WHERE period = ? AND service_key = 'garbage'
            """, (current_period,)).fetchone()
            self.assertIsNotNone(garbage)
            assert garbage is not None
            self.assertEqual("47.06", garbage["calculated"])
            self.assertIsNone(garbage["billed"])
            self.assertIsNone(conn.execute("""
                SELECT 1 FROM charges
                WHERE period = ? AND service_key = 'garbage'
            """, (historical_period,)).fetchone())

    def test_version_twenty_fills_existing_empty_current_garbage_charge(self):
        current_period = default_entry_period()
        current = datetime.strptime(current_period, "%Y-%m")
        previous_period = (current.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        db.init_db()
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES (?)", (current_period,))
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES (?, 'garbage', NULL, NULL, '0', 0)
            """, (current_period,))
            conn.execute("""
                INSERT INTO tariff_rates(component_id, effective_from, value)
                VALUES ((
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                ), ?, '47.06')
                ON CONFLICT(component_id, effective_from)
                DO UPDATE SET value = excluded.value
            """, (previous_period + "-01",))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 20")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            calculated = conn.execute("""
                SELECT calculated FROM charges
                WHERE period = ? AND service_key = 'garbage'
            """, (current_period,)).fetchone()["calculated"]
        self.assertEqual("47.06", calculated)

    def test_version_nineteen_preserves_history_and_provider_bill(self):
        current_period = default_entry_period()
        year, _month = map(int, current_period.split("-"))
        historical_period = f"{year - 1:04d}-12"
        db.init_db()
        with db.get_connection() as conn:
            conn.executemany("INSERT INTO periods(period) VALUES (?)", (
                (historical_period,), (current_period,),
            ))
            conn.executemany("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES (?, ?, ?, ?, '0', 0)
            """, (
                (historical_period, "garbage", "118.07", "120"),
                (current_period, "garbage", "118.07", "50.00"),
            ))
            conn.execute("""
                INSERT INTO tariff_rates(component_id, effective_from, value)
                VALUES ((
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                ), ?, '118.07')
            """, (historical_period + "-01",))
            conn.execute("""
                UPDATE tariff_rates SET value = '118.07'
                WHERE component_id = (
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                )
                  AND effective_from = ?
            """, (current_period + "-01",))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 19")
            conn.commit()

        with db.get_connection() as conn:
            before = read_source_account_ledger(conn, "garbage")
        db.init_db()
        with db.get_connection() as conn:
            after = read_source_account_ledger(conn, "garbage")

        self.assertEqual(Decimal("-170"), before.balance)
        self.assertEqual(before.periods[0], after.periods[0])
        with db.get_connection() as conn:
            current = conn.execute("""
                SELECT calculated, billed FROM charges
                WHERE period = ? AND service_key = 'garbage'
            """, (current_period,)).fetchone()
            historical_rate = conn.execute("""
                SELECT value FROM tariff_rates
                WHERE component_id = (
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                )
                  AND effective_from < ?
                ORDER BY effective_from DESC LIMIT 1
            """, (current_period + "-01",)).fetchone()
        assert current is not None
        assert historical_rate is not None
        self.assertEqual("47.06", current["calculated"])
        self.assertEqual("50.00", current["billed"])
        self.assertEqual("118.07", historical_rate["value"])

    def test_version_nineteen_does_not_create_charge_for_tariff_gap(self):
        current_period = default_entry_period()
        db.init_db()
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES (?)", (current_period,))
            conn.execute("""
                UPDATE tariff_rates SET value = NULL
                WHERE component_id = (
                    SELECT id FROM tariff_components
                    WHERE service_key = 'garbage' AND key = 'monthly'
                )
                  AND effective_from = ?
            """, (current_period + "-01",))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 19")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("""
                SELECT 1 FROM charges
                WHERE period = ? AND service_key = 'garbage'
            """, (current_period,)).fetchone())

    def test_legacy_payment_and_prepaid_status_become_separate_ledger_facts(self):
        insert_source_reading({
            "period": "2026-06",
            "elec_paid": 150,
            "elec_paid_status": 1,
            "elec_paid_date": "2026-07-10",
            "water_paid": 0,
            "water_paid_status": 2,
        })

        db.init_db()

        with db.get_connection() as conn:
            migrate_normalized_schema(conn)
            payment = conn.execute(
                "SELECT account_key, period, amount, paid_date FROM account_payments"
            ).fetchone()
            self.assertEqual("electricity", payment["account_key"])
            self.assertEqual("2026-06", payment["period"])
            self.assertEqual(Decimal("150"), Decimal(payment["amount"]))
            self.assertEqual("2026-07-10", payment["paid_date"])
            skipped = conn.execute(
                "SELECT period, service_key FROM charge_skips"
            ).fetchone()
            self.assertEqual(("2026-06", "water"), tuple(skipped))
            self.assertEqual(
                1, conn.execute("SELECT COUNT(*) FROM account_payments").fetchone()[0]
            )
            self.assertEqual(
                1, conn.execute("SELECT COUNT(*) FROM charge_skips").fetchone()[0]
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute("UPDATE account_payments SET amount = '1'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute("DELETE FROM charge_skips")
            conn.execute("""
                INSERT INTO account_balance_adjustments(
                    account_key, period, amount, reason
                ) VALUES ('water', '2026-06', '10', 'Початкова переплата')
            """)
            conn.execute("""
                INSERT INTO charge_skip_reversals(skip_id, reason)
                SELECT id, 'Помилковий пропуск' FROM charge_skips
                WHERE period = '2026-06' AND service_key = 'water'
            """)
            conn.execute("""
                INSERT INTO account_payment_reversals(payment_id, reason)
                SELECT id, 'Помилкова сума' FROM account_payments LIMIT 1
            """)
            conn.execute("""
                INSERT INTO account_balance_adjustment_reversals(
                    adjustment_id, reason
                ) SELECT id, 'Уточнення балансу'
                  FROM account_balance_adjustments LIMIT 1
            """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute(
                    "UPDATE account_balance_adjustments SET amount = '1'"
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute("DELETE FROM charge_skip_reversals")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute("DELETE FROM account_payment_reversals")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute("DELETE FROM account_balance_adjustment_reversals")

    def test_invalid_legacy_period_rolls_back_without_version_marker(self):
        insert_source_reading({"period": "2026-99"})

        with self.assertRaisesRegex(RuntimeError, "invalid legacy periods"):
            db.init_db()

        with db.get_connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone())

    def test_version_twenty_one_deduplicates_equal_monthly_and_daily_aliases(self):
        db.init_db()
        with db.get_connection() as conn:
            rate = conn.execute("""
                SELECT tr.component_id, tr.effective_from, tr.value
                FROM tariff_rates tr JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'water' AND tc.key = 'supply'
            """).fetchone()
            conn.execute(
                "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, ?)",
                (rate["component_id"], rate["effective_from"][:7], rate["value"]),
            )
            conn.execute("DELETE FROM schema_migrations WHERE version = 21")
            conn.commit()

        from application.composition import build_desktop_workflow

        build_desktop_workflow()

        with db.get_connection() as conn:
            rates = conn.execute("""
                SELECT tr.effective_from FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'water' AND tc.key = 'supply'
            """).fetchall()
        self.assertEqual(1, len(rates))
        self.assertTrue(rates[0]["effective_from"].endswith("-01"))

    def test_version_twenty_one_rejects_conflicting_monthly_and_daily_aliases(self):
        db.init_db()
        with db.get_connection() as conn:
            rate = conn.execute("""
                SELECT tr.component_id, tr.effective_from FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'water' AND tc.key = 'supply'
            """).fetchone()
            conn.execute(
                "INSERT INTO tariff_rates(component_id, effective_from, value) VALUES (?, ?, '999')",
                (rate["component_id"], rate["effective_from"][:7]),
            )
            conn.execute("DELETE FROM schema_migrations WHERE version = 21")
            conn.commit()

        with self.assertRaisesRegex(RuntimeError, "Conflicting monthly and daily"):
            db.init_db()

        with db.get_connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 21"
            ).fetchone())

    def test_fresh_database_seeds_current_tariffs(self):
        db.init_db()

        with db.get_connection() as conn:
            self.assertEqual(8, conn.execute("SELECT COUNT(*) FROM tariff_rates").fetchone()[0])
            bases = dict(conn.execute(
                "SELECT key, obligation_basis FROM utility_services"
            ))
            self.assertEqual("calculated", bases["gas"])
            self.assertEqual("calculated", bases["electricity"])
            self.assertEqual("calculated", bases["water"])
            self.assertEqual("billed", bases["gas_dist"])
            accounts = {
                row["key"]: (row["account_key"], row["reading_account_key"])
                for row in conn.execute(
                    "SELECT key, account_key, reading_account_key FROM utility_services"
                )
            }
            self.assertEqual(("gas", "gas_dist"), accounts["gas"])
            self.assertEqual(("gas_dist", "gas_dist"), accounts["gas_dist"])

    def test_gas_distribution_payment_is_migrated_to_its_own_account(self):
        insert_source_reading({
            "period": "2026-06",
            "gas_dist_paid": 130.58,
            "gas_dist_paid_status": 1,
        })

        db.init_db()

        with db.get_connection() as conn:
            conn.execute("DROP TRIGGER reject_account_payments_update")
            conn.execute("""
                UPDATE account_payments SET account_key = 'gas'
                WHERE source_service_key = 'gas_dist'
            """)
            conn.execute("""
                CREATE TRIGGER reject_account_payments_update
                BEFORE UPDATE ON account_payments
                BEGIN SELECT RAISE(ABORT, 'payment history is immutable'); END
            """)
            conn.execute("DELETE FROM schema_migrations WHERE version >= 15")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            payment = conn.execute("""
                SELECT account_key FROM account_payments
                WHERE source_service_key = 'gas_dist'
            """).fetchone()
            self.assertEqual("gas_dist", payment["account_key"])
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                conn.execute(
                    "UPDATE account_payments SET account_key = 'gas'"
                )

    def test_gas_account_split_rejects_ambiguous_active_balance_adjustment(self):
        db.init_db()
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO account_balance_adjustments(
                    account_key, period, amount, reason
                ) VALUES ('gas', '2026-06', '10', 'Стара корекція')
            """)
            conn.execute("DELETE FROM schema_migrations WHERE version >= 15")
            conn.commit()

        with self.assertRaisesRegex(
            RuntimeError, "active legacy gas balance adjustment"
        ):
            db.init_db()

    def test_version_sixteen_preserves_reversed_skip_as_append_only_events(self):
        db.init_db()
        with db.get_connection() as conn:
            for trigger in (
                "reject_charge_skips_update",
                "reject_charge_skips_delete",
                "reject_charge_skip_reversals_update",
                "reject_charge_skip_reversals_delete",
            ):
                conn.execute(f"DROP TRIGGER {trigger}")
            conn.execute("DROP TABLE charge_skip_reversals")
            conn.execute("DROP TABLE charge_skips")
            conn.execute("""
                CREATE TABLE charge_skips (
                    period TEXT NOT NULL,
                    service_key TEXT NOT NULL,
                    PRIMARY KEY(period, service_key),
                    FOREIGN KEY(period, service_key)
                        REFERENCES charges(period, service_key)
                )
            """)
            conn.execute("""
                CREATE TABLE charge_skip_reversals (
                    period TEXT NOT NULL,
                    service_key TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(period, service_key),
                    FOREIGN KEY(period, service_key)
                        REFERENCES charge_skips(period, service_key)
                )
            """)
            for name, table, action, message in (
                ("reject_charge_skips_update", "charge_skips", "UPDATE",
                 "skip history is immutable"),
                ("reject_charge_skips_delete", "charge_skips", "DELETE",
                 "skip history is immutable"),
                ("reject_charge_skip_reversals_update",
                 "charge_skip_reversals", "UPDATE",
                 "skip reversal history is immutable"),
                ("reject_charge_skip_reversals_delete",
                 "charge_skip_reversals", "DELETE",
                 "skip reversal history is immutable"),
            ):
                conn.execute(f"""
                    CREATE TRIGGER {name}
                    BEFORE {action} ON {table}
                    BEGIN SELECT RAISE(ABORT, '{message}'); END
                """)
            conn.execute("INSERT INTO periods(period) VALUES ('2026-06')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-06', 'garbage', NULL, '40', '0', 0)
            """)
            conn.execute("""
                INSERT INTO charge_skips(period, service_key)
                VALUES ('2026-06', 'garbage')
            """)
            conn.execute("""
                INSERT INTO charge_skip_reversals(
                    period, service_key, reason
                ) VALUES ('2026-06', 'garbage', 'Помилковий пропуск')
            """)
            conn.execute("""
                INSERT INTO account_balance_adjustments(
                    account_key, period, amount, reason
                ) VALUES ('gas', '2026-06', '10', 'Неоднозначна корекція')
            """)
            conn.execute("DELETE FROM schema_migrations WHERE version >= 15")
            conn.commit()

        with self.assertRaisesRegex(
            RuntimeError, "active legacy gas balance adjustment"
        ):
            db.init_db()

        with db.get_connection() as conn:
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(charge_skips)")
            }
            self.assertNotIn("id", columns)
            self.assertEqual(
                1, conn.execute(
                    "SELECT COUNT(*) FROM charge_skip_reversals"
                ).fetchone()[0],
            )
            self.assertIsNone(conn.execute("""
                SELECT 1 FROM schema_migrations WHERE version = 16
            """).fetchone())
            triggers = {
                row["name"] for row in conn.execute("""
                    SELECT name FROM sqlite_master
                    WHERE type = 'trigger' AND name LIKE 'reject_charge_skip%'
                """)
            }
            self.assertEqual(4, len(triggers))
            conn.execute("""
                INSERT INTO account_balance_adjustment_reversals(
                    adjustment_id, reason
                )
                SELECT id, 'Визначено окремо'
                FROM account_balance_adjustments
                WHERE account_key = 'gas'
            """)
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(charge_skips)")
            }
            self.assertIn("id", columns)
            self.assertEqual(
                1, conn.execute(
                    "SELECT COUNT(*) FROM charge_skip_reversals"
                ).fetchone()[0],
            )
        with db.get_connection() as conn:
            conn.execute("INSERT INTO charge_skips(period,service_key) VALUES ('2026-06','garbage')")
            conn.commit()

    def test_version_six_current_month_seed_is_repaired_for_default_entry(self):
        db.init_db()
        with db.get_connection() as conn:
            current_period = datetime.now().strftime("%Y-%m")
            conn.execute("UPDATE tariff_rates SET effective_from = ?", (current_period + "-01",))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 7")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            repaired = conn.execute(
                "SELECT COUNT(*) FROM tariff_rates WHERE effective_from = ?",
                (default_entry_period() + "-01",),
            ).fetchone()[0]
            self.assertEqual(8, repaired)
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 9"
            ).fetchone())

    def test_version_seven_upgrade_preserves_normalized_authoritative_value(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            channel_id = conn.execute("""
                SELECT id FROM meter_channels
                WHERE service_key = 'electricity' AND key = 'day'
            """).fetchone()[0]
            conn.execute("""
                UPDATE meter_readings SET value = '999'
                WHERE period = '2026-06' AND channel_id = ?
            """, (channel_id,))
            conn.execute("DELETE FROM schema_migrations WHERE version >= 8")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            value = conn.execute("""
                SELECT mr.value FROM meter_readings mr
                JOIN meter_channels mc ON mc.id = mr.channel_id
                WHERE mr.period = '2026-06'
                  AND mc.service_key = 'electricity' AND mc.key = 'day'
            """).fetchone()[0]
        self.assertEqual("999", value)

    def test_authoritative_marker_blocks_direct_legacy_mutations(self):
        db.init_db()
        with db.get_connection() as conn:
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.execute("INSERT INTO readings(period) VALUES ('2025-12')")
            conn.execute("""
                INSERT INTO normalized_state(key, value) VALUES ('authoritative', '1')
            """)
            conn.commit()
        statements = (
            "INSERT INTO readings(period) VALUES ('2026-01')",
            "UPDATE readings SET period = period",
            "DELETE FROM readings",
            "INSERT INTO tariffs(service_name, value) VALUES ('blocked', 1)",
            "UPDATE tariffs SET value = value",
            "DELETE FROM tariffs",
        )
        for statement in statements:
            with self.subTest(statement=statement), db.get_connection() as conn:
                with self.assertRaisesRegex(Exception, "read-only after normalized cutover"):
                    conn.execute(statement)

    def test_tariff_history_preserves_value_gaps(self):
        common = {
            "elec_night_tariff": 2.16,
            "gas_tariff": 7.95689,
            "gas_dist_tariff": 1.848,
            "water_supply_tariff": 14.17,
            "water_drainage_tariff": 13.22,
            "water_sub_tariff": 28.10,
            "garbage_tariff": 118.07,
        }
        insert_source_reading(dict(common, period="2026-05", elec_day_tariff=4.32))
        insert_source_reading(dict(common, period="2026-06", elec_day_tariff=None))
        insert_source_reading(dict(common, period="2026-07", elec_day_tariff=4.32))

        db.init_db()

        with db.get_connection() as conn:
            transitions = conn.execute("""
                SELECT tr.effective_from, tr.value
                FROM tariff_rates tr
                JOIN tariff_components tc ON tc.id = tr.component_id
                WHERE tc.service_key = 'electricity' AND tc.key = 'day'
                ORDER BY tr.effective_from
            """).fetchall()
        self.assertEqual(
            [("2026-05-01", "4.32"), ("2026-06-01", None), ("2026-07-01", "4.32")],
            [(row["effective_from"], row["value"]) for row in transitions],
        )

    def test_version_one_database_is_upgraded_with_charge_quantities(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            conn.execute("""
                INSERT INTO accounts(service_name, account_number) VALUES ('gas', 'G-1')
                ON CONFLICT(service_name) DO UPDATE SET account_number = excluded.account_number
            """)
            conn.commit()
        with db.get_connection() as conn:
            conn.execute("DROP TABLE charge_quantities")
            conn.execute("DELETE FROM schema_migrations WHERE version >= 2")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.execute("UPDATE utility_services SET account_number = '' WHERE key = 'gas_dist'")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            self.assertEqual(2, conn.execute(
                "SELECT COUNT(*) FROM charge_quantities"
            ).fetchone()[0])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone())
            self.assertEqual("", conn.execute(
                "SELECT account_number FROM utility_services WHERE key = 'gas_dist'"
            ).fetchone()[0])

    def test_version_two_database_receives_projection_metadata(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            conn.execute(
                "INSERT INTO accounts(service_name, account_number) VALUES ('heating', 'H-OLD')"
            )
            conn.execute("""
                INSERT INTO utility_services
                    (key, title, billing_mode, account_number, sort_order, active)
                VALUES ('heating', 'Теплопостачання', 'billed_only', 'H-OLD', 5, 1)
            """)
            conn.execute("DELETE FROM schema_migrations WHERE version >= 3")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.execute("ALTER TABLE utility_services DROP COLUMN catalog_mode")
            conn.execute("ALTER TABLE utility_services DROP COLUMN account_key")
            conn.execute("ALTER TABLE utility_services DROP COLUMN reading_caption")
            conn.execute("ALTER TABLE utility_services DROP COLUMN empty_description")
            conn.execute("ALTER TABLE meter_channels DROP COLUMN show_unit")
            conn.execute("ALTER TABLE tariff_components DROP COLUMN unit")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            gas_dist = conn.execute("""
                SELECT account_key, reading_caption, empty_description
                FROM utility_services WHERE key = 'gas_dist'
            """).fetchone()
            quantity = conn.execute("""
                SELECT unit FROM tariff_components
                WHERE service_key = 'gas_dist' AND key = 'distribution'
            """).fetchone()
            self.assertEqual(("gas_dist", "Обсяг:", "Обсяг:"), tuple(gas_dist))
            self.assertEqual("м³", quantity["unit"])
            self.assertEqual("heating", conn.execute(
                "SELECT account_key FROM utility_services WHERE key = 'heating'"
            ).fetchone()[0])
            self.assertEqual("billed_only", conn.execute(
                "SELECT catalog_mode FROM utility_services WHERE key = 'heating'"
            ).fetchone()[0])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone())

    def test_version_three_database_receives_explicit_catalog_modes(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            conn.execute("""
                INSERT INTO utility_services
                    (key, title, billing_mode, account_key, sort_order, active)
                VALUES ('custom_meter', 'Custom meter', 'calculated',
                        'custom_meter', 10, 1)
            """)
            conn.execute("""
                INSERT INTO meter_channels
                    (service_key, key, title, unit, show_unit, sort_order, active)
                VALUES ('custom_meter', 'main', 'Main', 'm3', 0, 0, 1)
            """)
            conn.execute("""
                INSERT INTO utility_services
                    (key, title, billing_mode, account_key, sort_order, active)
                VALUES ('custom_heating', 'Custom heating', 'billed_only',
                        'custom_heating', 11, 1)
            """)
            conn.execute("""
                INSERT INTO charges(period, service_key, calculated, billed, paid, status)
                VALUES ('2026-05', 'custom_heating', NULL, '500', '0', 0)
            """)
            conn.execute("DELETE FROM schema_migrations WHERE version >= 4")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.execute("ALTER TABLE utility_services DROP COLUMN catalog_mode")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            modes = dict(conn.execute(
                "SELECT key, catalog_mode FROM utility_services"
            ))
            self.assertEqual("metered", modes["electricity"])
            self.assertEqual("metered", modes["gas_dist"])
            self.assertEqual("fixed", modes["garbage"])
            self.assertEqual("metered", modes["custom_meter"])
            self.assertEqual("billed_only", modes["custom_heating"])
            self.assertEqual("500", conn.execute("""
                SELECT billed FROM charges
                WHERE period = '2026-05' AND service_key = 'custom_heating'
            """).fetchone()[0])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone())

    def test_version_four_database_receives_charge_line_snapshots_table(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            conn.execute("DROP TABLE charge_lines")
            conn.execute("DELETE FROM schema_migrations WHERE version >= 5")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            self.assertIsNotNone(conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'charge_lines'
            """).fetchone())
            self.assertEqual(10, conn.execute(
                "SELECT COUNT(*) FROM charges"
            ).fetchone()[0])
            self.assertEqual(0, conn.execute(
                "SELECT COUNT(*) FROM charge_lines"
            ).fetchone()[0])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 5"
            ).fetchone())

    def test_version_five_database_receives_quantity_defaults(self):
        self._prepare_legacy_history()
        with db.get_connection() as conn:
            conn.execute("DROP TABLE quantity_defaults")
            conn.execute("DELETE FROM schema_migrations WHERE version >= 6")
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.commit()

        db.init_db()

        with db.get_connection() as conn:
            default = conn.execute("""
                SELECT qd.value
                FROM quantity_defaults qd
                JOIN tariff_components tc ON tc.id = qd.component_id
                WHERE tc.service_key = 'gas_dist' AND tc.key = 'distribution'
            """).fetchone()
            self.assertEqual("70.66", default["value"])
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 6"
            ).fetchone())


if __name__ == "__main__":
    unittest.main()
