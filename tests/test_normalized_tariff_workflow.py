import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from inspect import Parameter, signature
from pathlib import Path

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from adapters.tariff_settings import SQLiteTariffSettingsReader
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode
from core.tariff_workflow import (
    RateUpdate,
    TariffMonthSnapshot,
    plan_tariff_month,
)


class NormalizedTariffWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "tariffs.sqlite3"
        db.init_db()
        self.catalog = SQLiteUtilityCatalog()
        self.periods = SQLiteNormalizedPeriodWorkflow()
        self.ledger = SQLiteAccountLedger()
        self.tariffs = SQLiteNormalizedTariffWorkflow(
            clock=lambda: datetime(2026, 7, 22),
        )
        self.catalog.save(UtilityDefinition(
            key="hoa", title="ОСББ", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Абонплата", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("100")),),
            ),),
        ))

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_recalculates_only_previous_unpaid_charge(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        self.periods.save("2026-07", (UtilityPeriodInput("hoa"),))
        self.tariffs.apply((RateUpdate(
            "hoa", "monthly", "2026-06", Decimal("120")
        ),), requested_recalculation_target="2026-06")

        reader = NormalizedPeriodReader()
        june = reader.get_utility_details("2026-06", "hoa")
        july = reader.get_utility_details("2026-07", "hoa")
        assert june is not None
        assert july is not None
        self.assertEqual(Decimal("120.00"), june.calculated)
        self.assertIsNone(june.billed)
        self.assertEqual(Decimal("100.00"), july.calculated)

    def test_month_planner_canonicalizes_replacement_cleanup_and_null_rows(self):
        inherited = TariffMonthSnapshot(Decimal("100"), (
            ("2026-06-15", Decimal("120")),
            ("2026-06-20", Decimal("130")),
        ), "2026-06-01")
        self.assertEqual(
            (("2026-06-20", Decimal("120")),),
            plan_tariff_month(inherited, "2026-06-20", Decimal("120")).rows,
        )
        self.assertEqual(
            (),
            plan_tariff_month(inherited, "2026-06-20", Decimal("100")).rows,
        )
        self.assertEqual(
            (("2026-06-01", None),),
            plan_tariff_month(inherited, "2026-06-01", None).rows,
        )
        null_at_start = TariffMonthSnapshot(None, (("2026-06-01", None),), "2026-06-01")
        self.assertEqual(
            (("2026-06-01", None),),
            plan_tariff_month(null_at_start, "2026-06-20", None).rows,
        )

    def test_month_planner_rejects_invalid_and_snapshot_out_of_month_dates(self):
        snapshot = TariffMonthSnapshot(Decimal("100"), (), "2026-06-01")
        with self.assertRaises(PeriodCalculationError):
            plan_tariff_month(snapshot, "2026-06-31", Decimal("120"))
        with self.assertRaisesRegex(PeriodCalculationError, "snapshot month"):
            plan_tariff_month(snapshot, "2026-07-01", Decimal("120"))

    def test_snapshot_requires_canonical_first_day_and_strict_in_month_rows(self):
        self.assertIs(
            Parameter.empty,
            signature(TariffMonthSnapshot).parameters["month_start"].default,
        )
        for month_start in ("2026-06", "2026-06-02", "2026-6-01", "2026-06-31"):
            with self.subTest(month_start=month_start):
                with self.assertRaises(PeriodCalculationError):
                    TariffMonthSnapshot(Decimal("100"), (), month_start)
        for rows in (
            (("2026-07-01", Decimal("120")),),
            (("2026-06-15", Decimal("120")), ("2026-06-15", Decimal("130"))),
            (("2026-06-20", Decimal("120")), ("2026-06-15", Decimal("130"))),
        ):
            with self.subTest(rows=rows):
                with self.assertRaises(PeriodCalculationError):
                    TariffMonthSnapshot(Decimal("100"), rows, "2026-06-01")

    def test_snapshot_apply_moves_null_override_and_then_cleans_it_up(self):
        initial = TariffMonthSnapshot(Decimal("100"), (), "2026-06-01")
        self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06-15", None),),
                           expected_snapshots={("hoa", "monthly"): initial})
        null_at_fifteenth = TariffMonthSnapshot(Decimal("100"), (
            ("2026-06-15", None),
        ), "2026-06-01")
        self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06-20", None),),
                           expected_snapshots={("hoa", "monthly"): null_at_fifteenth})
        null_at_twentieth = TariffMonthSnapshot(Decimal("100"), (
            ("2026-06-20", None),
        ), "2026-06-01")
        self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06-20", Decimal("100")),),
                           expected_snapshots={("hoa", "monthly"): null_at_twentieth})

        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertEqual(
            [("2026-01-01", Decimal("100"))],
            [(rate.effective_from, rate.value)
             for rate in definition.components[0].rates],
        )

    def test_later_snapshot_conflict_rolls_back_earlier_month_replacement_and_recalculation(self):
        self.catalog.save(UtilityDefinition(
            key="later", title="Later", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("10")),),
            ),),
        ))
        self.periods.save("2026-06", (
            UtilityPeriodInput("hoa"), UtilityPeriodInput("later"),
        ))
        reader = NormalizedPeriodReader()
        before = tuple(reader.get_utility_details("2026-06", key)
                       for key in ("hoa", "later"))
        with self.assertRaisesRegex(PeriodCalculationError, "changed since"):
            self.tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-06-15", Decimal("120")),
                RateUpdate("later", "monthly", "2026-06-15", Decimal("20")),
            ), expected_snapshots={
                ("hoa", "monthly"): TariffMonthSnapshot(Decimal("100"), (), "2026-06-01"),
                ("later", "monthly"): TariffMonthSnapshot(Decimal("999"), (), "2026-06-01"),
            }, requested_recalculation_target="2026-06")

        after = tuple(reader.get_utility_details("2026-06", key)
                      for key in ("hoa", "later"))
        self.assertEqual(before, after)
        for key, value in (("hoa", Decimal("100")), ("later", Decimal("10"))):
            definition = self.catalog.get(key)
            assert definition is not None
            self.assertEqual(
                [("2026-01-01", value)],
                [(rate.effective_from, rate.value)
                 for rate in definition.components[0].rates],
            )

    def test_later_snapshot_conflict_performs_no_tariff_write_before_rejection(self):
        self.catalog.save(UtilityDefinition(
            key="later_trace", title="Later", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("10")),),
            ),),
        ))
        statements = []

        @contextmanager
        def traced_connection():
            with db.get_connection() as connection:
                connection.set_trace_callback(statements.append)
                yield connection

        tariffs = SQLiteNormalizedTariffWorkflow(
            traced_connection, clock=lambda: datetime(2026, 7, 22),
        )
        with self.assertRaisesRegex(PeriodCalculationError, "changed since"):
            tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-06-15", Decimal("120")),
                RateUpdate("later_trace", "monthly", "2026-06-15", Decimal("20")),
            ), expected_snapshots={
                ("hoa", "monthly"): TariffMonthSnapshot(Decimal("100"), (), "2026-06-01"),
                ("later_trace", "monthly"): TariffMonthSnapshot(Decimal("999"), (), "2026-06-01"),
            })
        self.assertFalse(any(
            statement.lstrip().upper().startswith((
                "DELETE FROM TARIFF_RATES", "INSERT INTO TARIFF_RATES",
                "UPDATE TARIFF_RATES",
            )) for statement in statements
        ))

    def test_adapter_rejects_cross_month_or_malformed_snapshot_before_tariff_dml(self):
        statements = []

        @contextmanager
        def traced_connection():
            with db.get_connection() as connection:
                connection.set_trace_callback(statements.append)
                yield connection

        tariffs = SQLiteNormalizedTariffWorkflow(
            traced_connection, clock=lambda: datetime(2026, 7, 22),
        )
        cases = (
            TariffMonthSnapshot(Decimal("100"), (), "2026-07-01"),
            object(),
        )
        for snapshot in cases:
            with self.subTest(snapshot=snapshot):
                statements.clear()
                with self.assertRaisesRegex(PeriodCalculationError, "changed since"):
                    tariffs.apply(
                        (RateUpdate("hoa", "monthly", "2026-06-15", Decimal("120")),),
                        expected_snapshots={("hoa", "monthly"): snapshot},
                    )
                self.assertFalse(any(
                    statement.lstrip().upper().startswith((
                        "DELETE FROM TARIFF_RATES", "INSERT INTO TARIFF_RATES",
                        "UPDATE TARIFF_RATES",
                    )) for statement in statements
                ))

    def test_day_one_replacement_deletes_later_rows_and_recalculates_only_changed_service(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        snapshot = TariffMonthSnapshot(Decimal("100"), (
            ("2026-06-15", Decimal("120")),
            ("2026-06-20", Decimal("130")),
        ), "2026-06-01")
        # Establish the later rows without a recalculation request.
        self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06-15", Decimal("120")),))
        self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06-20", Decimal("130")),))
        result = self.tariffs.apply((
            RateUpdate("hoa", "monthly", "2026-06-01", Decimal("110")),
        ), expected_snapshots={("hoa", "monthly"): snapshot},
           requested_recalculation_target="2026-06")
        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertEqual(("hoa",), result.recalculated_services)
        self.assertEqual(
            [("2026-06-01", Decimal("110"))],
            [(rate.effective_from, rate.value)
             for rate in definition.components[0].rates if rate.effective_from.startswith("2026-06")],
        )

    def test_water_recalculation_changes_only_the_three_line_previous_snapshot(self):
        tariffs = SQLiteNormalizedTariffWorkflow(
            clock=lambda: datetime(2026, 8, 22),
        )
        tariffs.apply((
            RateUpdate("water", "supply", "2026-06", Decimal("14.17")),
            RateUpdate("water", "drainage", "2026-06", Decimal("13.22")),
            RateUpdate("water", "subscription", "2026-06", Decimal("28.10")),
        ))
        self.periods.save("2026-06", (UtilityPeriodInput(
            "water", readings=(NamedValue("main", Decimal("100")),),
        ),))
        self.periods.save("2026-07", (UtilityPeriodInput(
            "water", readings=(NamedValue("main", Decimal("110")),),
        ),))
        self.periods.save("2026-08", (UtilityPeriodInput(
            "water", readings=(NamedValue("main", Decimal("120")),),
        ),))
        reader = NormalizedPeriodReader()
        may_before = reader.get_utility_details("2026-06", "water")
        june_before = reader.get_utility_details("2026-07", "water")
        july_before = reader.get_utility_details("2026-08", "water")
        assert may_before is not None and june_before is not None and july_before is not None
        self.assertEqual(3, len(june_before.lines))

        result = tariffs.apply((RateUpdate(
            "water", "supply", "2026-07", Decimal("20"),
        ),), requested_recalculation_target="2026-07")

        may_after = reader.get_utility_details("2026-06", "water")
        june_after = reader.get_utility_details("2026-07", "water")
        july_after = reader.get_utility_details("2026-08", "water")
        assert may_after is not None and june_after is not None and july_after is not None
        self.assertEqual(("water",), result.recalculated_services)
        self.assertEqual(may_before.calculated, may_after.calculated)
        self.assertEqual(may_before.lines, may_after.lines)
        self.assertNotEqual(june_before.calculated, june_after.calculated)
        self.assertEqual(3, len(june_after.lines))
        self.assertEqual(july_before.calculated, july_after.calculated)
        self.assertEqual(july_before.lines, july_after.lines)

    def test_invalid_batch_rolls_back_rate_and_recalculation(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))

        with self.assertRaises(PeriodCalculationError):
            self.tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),
                RateUpdate("hoa", "missing", "2026-06", Decimal("5")),
            ), requested_recalculation_target="2026-06")

        details = NormalizedPeriodReader().get_utility_details("2026-06", "hoa")
        definition = self.catalog.get("hoa")
        assert details is not None
        assert definition is not None
        self.assertEqual(Decimal("100.00"), details.calculated)
        self.assertEqual(Decimal("100"), definition.components[0].rates[0].value)

    def test_effective_date_aliases_are_rejected_atomically(self):
        with self.assertRaisesRegex(PeriodCalculationError, "unique"):
            self.tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),
                RateUpdate("hoa", "monthly", "2026-06-01", Decimal("130")),
            ))

        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertEqual(
            [("2026-01-01", Decimal("100"))],
            [(rate.effective_from, rate.value) for rate in definition.components[0].rates],
        )

    def test_tariff_prompt_charge_lookup_is_specific_to_target_period(self):
        self.periods.save("2026-05", (UtilityPeriodInput("hoa"),))

        settings = SQLiteTariffSettingsReader()

        self.assertTrue(settings.has_charges({"hoa"}, "2026-05"))
        self.assertFalse(settings.has_charges({"hoa"}, "2026-06"))

    def test_mixed_batch_recalculates_present_target_and_skips_missing_target_charge(self):
        self.catalog.save(UtilityDefinition(
            key="missing_target", title="Missing target", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("10")),),
            ),),
        ))
        self.periods.save("2026-05", (UtilityPeriodInput("missing_target"),))
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        reader = NormalizedPeriodReader()
        older_before = reader.get_utility_details("2026-05", "missing_target")
        target_before = reader.get_utility_details("2026-06", "hoa")
        assert older_before is not None and target_before is not None

        result = self.tariffs.apply((
            RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),
            RateUpdate("missing_target", "monthly", "2026-06", Decimal("20")),
        ), requested_recalculation_target="2026-06")

        older_after = reader.get_utility_details("2026-05", "missing_target")
        target_after = reader.get_utility_details("2026-06", "hoa")
        assert older_after is not None and target_after is not None
        self.assertEqual(("hoa",), result.recalculated_services)
        self.assertEqual(
            (("missing_target", "no charge for the target period"),),
            result.skipped_services,
        )
        self.assertNotEqual(target_before.calculated, target_after.calculated)
        self.assertEqual(older_before.calculated, older_after.calculated)
        self.assertEqual(older_before.lines, older_after.lines)
        missing_catalog = self.catalog.get("missing_target")
        assert missing_catalog is not None
        self.assertEqual(
            Decimal("20"),
            next(rate.value for rate in missing_catalog.components[0].rates if rate.effective_from == "2026-06-01"),
        )

    def test_fully_paid_target_recalculates_and_preserves_all_ledger_facts(self):
        self.periods.save("2026-05", (UtilityPeriodInput("hoa"),))
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        self.ledger.append_payment("2026-06", "hoa", Decimal("100"), "2026-06-15")
        payment = self.ledger.list_payments("2026-06", "hoa")[0]
        self.ledger.reverse_payment("2026-06", "hoa", payment.id, "correct")
        self.ledger.append_payment("2026-06", "hoa", Decimal("100"), "2026-06-16")
        self.ledger.append_adjustment("hoa", "2026-06", Decimal("1"), "credit")
        adjustment = self.ledger.list_adjustments("hoa")[0]
        self.ledger.reverse_adjustment("hoa", adjustment.id, "correct")
        self.ledger.append_adjustment("hoa", "2026-06", Decimal("2"), "credit")
        reader = NormalizedPeriodReader()
        older_before = reader.get_utility_details("2026-05", "hoa")
        target_before = reader.get_utility_details("2026-06", "hoa")
        assert older_before is not None and target_before is not None
        with db.get_connection() as conn:
            facts_before = {table: tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1")) for table in (
                "account_payments", "account_payment_reversals", "account_balance_adjustments", "account_balance_adjustment_reversals",
            )}

        result = self.tariffs.apply((RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),), requested_recalculation_target="2026-06")

        older_after = reader.get_utility_details("2026-05", "hoa")
        target_after = reader.get_utility_details("2026-06", "hoa")
        assert older_after is not None and target_after is not None
        with db.get_connection() as conn:
            facts_after = {table: tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1")) for table in facts_before}
        self.assertEqual(("hoa",), result.recalculated_services)
        self.assertEqual(older_before.calculated, older_after.calculated)
        self.assertEqual(older_before.lines, older_after.lines)
        self.assertNotEqual(target_before.calculated, target_after.calculated)
        self.assertEqual(facts_before, facts_after)

    def test_baseline_conflict_rolls_back_every_rate_and_snapshot_in_a_multi_update_batch(self):
        self.catalog.save(UtilityDefinition(
            key="independent", title="Independent", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("10")),),
            ),),
        ))
        self.periods.save("2026-06", (
            UtilityPeriodInput("hoa"), UtilityPeriodInput("independent"),
        ))
        reader = NormalizedPeriodReader()
        hoa_before = reader.get_utility_details("2026-06", "hoa")
        independent_before = reader.get_utility_details("2026-06", "independent")
        assert hoa_before is not None and independent_before is not None

        with self.assertRaisesRegex(PeriodCalculationError, "changed since"):
            self.tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),
                RateUpdate("independent", "monthly", "2026-06", Decimal("20")),
            ), expected_values={
                ("hoa", "monthly"): Decimal("100"),
                ("independent", "monthly"): Decimal("999"),
            }, requested_recalculation_target="2026-06")

        hoa_after = reader.get_utility_details("2026-06", "hoa")
        independent_after = reader.get_utility_details("2026-06", "independent")
        assert hoa_after is not None and independent_after is not None
        self.assertEqual(hoa_before.calculated, hoa_after.calculated)
        self.assertEqual(hoa_before.lines, hoa_after.lines)
        self.assertEqual(independent_before.calculated, independent_after.calculated)
        self.assertEqual(independent_before.lines, independent_after.lines)
        hoa_catalog = self.catalog.get("hoa")
        independent_catalog = self.catalog.get("independent")
        assert hoa_catalog is not None and independent_catalog is not None
        self.assertEqual(Decimal("100"), hoa_catalog.components[0].rates[0].value)
        self.assertEqual(Decimal("10"), independent_catalog.components[0].rates[0].value)

    def test_recalculation_leaves_all_ledger_and_reversal_tables_exactly_unchanged(self):
        self.catalog.save(UtilityDefinition(
            key="hoa_sibling", title="Sibling", billing_mode=BillingMode.FIXED,
            account_key="hoa", components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("1")),),
            ),),
        ))
        self.periods.save("2026-06", (
            UtilityPeriodInput("hoa"), UtilityPeriodInput("hoa_sibling"),
        ))
        self.ledger.append_payment("2026-06", "hoa", Decimal("1"), "2026-06-15")
        self.ledger.append_payment("2026-06", "hoa_sibling", Decimal("2"), "2026-06-16")
        payment = next(item for item in self.ledger.list_payments("2026-06", "hoa_sibling"))
        self.ledger.reverse_payment("2026-06", "hoa_sibling", payment.id, "correction")
        self.ledger.append_adjustment("hoa", "2026-06", Decimal("3"), "credit")
        self.ledger.append_adjustment("hoa", "2026-06", Decimal("-1"), "debit")
        adjustment = next(
            item for item in self.ledger.list_adjustments("hoa") if item.amount == Decimal("-1")
        )
        self.ledger.reverse_adjustment("hoa", adjustment.id, "correction")
        reader = NormalizedPeriodReader()
        before = reader.get_utility_details("2026-06", "hoa")
        assert before is not None
        with db.get_connection() as conn:
            tables_before = {
                table: tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1"))
                for table in (
                    "account_payments", "account_payment_reversals",
                    "account_balance_adjustments", "account_balance_adjustment_reversals",
                )
            }

        result = self.tariffs.apply((RateUpdate(
            "hoa", "monthly", "2026-06", Decimal("120"),
        ),), requested_recalculation_target="2026-06")

        after = reader.get_utility_details("2026-06", "hoa")
        assert after is not None
        with db.get_connection() as conn:
            tables_after = {
                table: tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1"))
                for table in tables_before
            }
        self.assertTrue(all(tables_before.values()))
        self.assertEqual(tables_before, tables_after)
        self.assertEqual(("hoa",), result.recalculated_services)
        self.assertNotEqual(before.calculated, after.calculated)

    def test_noncurrent_recalculation_targets_save_rates_without_mutating_snapshots(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        for period in ("2026-05", "2026-07", "2026-08"):
            with self.subTest(period=period):
                result = self.tariffs.apply((RateUpdate(
                    "hoa", "monthly", period, Decimal("120"),
                ),), requested_recalculation_target=period)
                details = NormalizedPeriodReader().get_utility_details("2026-06", "hoa")
                assert details is not None
                self.assertEqual(Decimal("100.00"), details.calculated)
                self.assertEqual((), result.recalculated_services)

    def test_confirmation_saves_expired_target_without_rewriting_its_charge(self):
        now = [datetime(2026, 7, 22)]
        tariffs = SQLiteNormalizedTariffWorkflow(clock=lambda: now[0])
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        now[0] = datetime(2026, 8, 1)

        result = tariffs.apply((RateUpdate(
            "hoa", "monthly", "2026-06", Decimal("120"),
        ),), requested_recalculation_target="2026-06")

        details = NormalizedPeriodReader().get_utility_details("2026-06", "hoa")
        assert details is not None
        self.assertEqual(Decimal("100.00"), details.calculated)
        self.assertEqual((), result.recalculated_services)
        self.assertEqual("hoa", result.skipped_services[0][0])

    def test_clock_is_sampled_after_the_write_lock_begins(self):
        state = {"begun": False}

        class LockAwareConnection:
            def __init__(self, connection):
                self.connection = connection

            def __enter__(self):
                return self

            def __exit__(self, *arguments):
                self.connection.close()

            def execute(self, statement, *arguments):
                if statement == "BEGIN IMMEDIATE":
                    state["begun"] = True
                return self.connection.execute(statement, *arguments)

            def commit(self):
                return self.connection.commit()

            def rollback(self):
                return self.connection.rollback()

        def clock():
            self.assertTrue(state["begun"])
            return datetime(2026, 7, 22)

        def connections():
            connection = sqlite3.connect(db.DB_PATH)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return LockAwareConnection(connection)

        tariffs = SQLiteNormalizedTariffWorkflow(connections, clock=clock)
        tariffs.apply((RateUpdate("hoa", "monthly", "2026-06", Decimal("120")),))

    def test_builtin_tariff_updates_normalized_history_only(self):
        self.tariffs.apply((RateUpdate(
            "electricity", "day", "2026-06", Decimal("5")
        ),))

        electricity = self.catalog.get("electricity")
        assert electricity is not None
        day = next(item for item in electricity.components if item.key == "day")
        self.assertEqual(
            Decimal("5"),
            next(rate.value for rate in day.rates if rate.effective_from == "2026-06-01"),
        )
        with db.get_connection() as conn:
            legacy = conn.execute(
                "SELECT value FROM tariffs WHERE service_name='electricity_day'"
            ).fetchone()[0]
        self.assertEqual(4.32, legacy)

        with self.assertRaisesRegex(Exception, "unavailable after normalized cutover"):
            db.import_legacy_reading({
                "period": "2026-06", "elec_day_tariff": 1.23,
            })
        electricity = self.catalog.get("electricity")
        assert electricity is not None
        day_after_legacy_write = next(
            item for item in electricity.components
            if item.key == "day"
        )
        self.assertEqual(
            Decimal("5"),
            next(
                rate.value for rate in day_after_legacy_write.rates
                if rate.effective_from == "2026-06-01"
            ),
        )

    def test_null_gap_is_stored_without_recalc_but_rolls_back_failed_recalc(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        gap = RateUpdate("hoa", "monthly", "2026-06", None)

        with self.assertRaisesRegex(PeriodCalculationError, "unavailable"):
            self.tariffs.apply((gap,), requested_recalculation_target="2026-06")
        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertEqual(
            Decimal("100"), definition.components[0].rates[0].value
        )

        self.tariffs.apply((gap,))
        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertIsNone(next(
            rate.value for rate in definition.components[0].rates
            if rate.effective_from == "2026-06-01"
        ))


if __name__ == "__main__":
    unittest.main()
