import tempfile
import unittest
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.period_workflow import (
    BilledUpdate,
    AmountUpdate,
    CalculationDetailsStatus,
    NamedValue,
    PaymentUpdate,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode, PaymentStatus
from db_migrations import default_entry_period


class SQLiteNormalizedPeriodWorkflowTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "workflow.sqlite3"
        db.init_db()
        self.catalog = SQLiteUtilityCatalog()
        self.workflow = SQLiteNormalizedPeriodWorkflow()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def test_saves_hot_water_calculation_and_rejects_later_input_edit(self):
        self.catalog.save(UtilityDefinition(
            key="hot_water", title="Гаряча вода", billing_mode=BillingMode.METERED,
            account_number="HW-1", reading_caption="Показник:", sort_order=5,
            channels=(MeterChannelDefinition("main", "Вода", "м³", True),),
            components=(
                TariffComponentDefinition(
                    "supply", "Постачання", ChargeKind.METERED,
                    channel_key="main",
                    rates=(TariffRateDefinition("2026-01", Decimal("25")),),
                ),
                TariffComponentDefinition(
                    "subscription", "Абонплата", ChargeKind.FIXED,
                    rates=(TariffRateDefinition("2026-01", Decimal("30")),),
                ),
            ),
        ))
        self.workflow.save("2026-06", (
            UtilityPeriodInput("hot_water", readings=(NamedValue("main", Decimal("100")),)),
        ))
        result = self.workflow.save("2026-07", (
            UtilityPeriodInput(
                "hot_water", readings=(NamedValue("main", Decimal("104")),),
                billed=AmountUpdate(Decimal("131.50")),
            ),
        ))[0]
        self.assertEqual(Decimal("130.00"), result.total)
        details = NormalizedPeriodReader().get_utility_details("2026-07", "hot_water")
        lines = details.lines
        self.assertEqual(CalculationDetailsStatus.SNAPSHOT, details.calculation_details)
        self.assertEqual(Decimal("104"), details.readings[0].value)
        self.assertEqual(Decimal("100"), details.readings[0].previous)
        self.assertEqual(["supply", "subscription"], [line.component_key for line in lines])
        self.assertEqual(Decimal("4"), lines[0].quantity)
        self.assertEqual(Decimal("25"), lines[0].rate)
        self.assertEqual(Decimal("100.00"), lines[0].amount)
        self.assertIsNone(lines[1].quantity)
        self.assertEqual(Decimal("30"), lines[1].rate)
        self.assertEqual(Decimal("30.00"), lines[1].amount)
        with db.get_connection() as conn:
            conn.execute("""
                UPDATE charges SET paid = '0', status = 2, paid_date = NULL
                WHERE period = '2026-07' AND service_key = 'hot_water'
            """)
            conn.commit()

        with self.assertRaisesRegex(PeriodCalculationError, "already exists"):
            self.workflow.save("2026-07", (
                UtilityPeriodInput(
                    "hot_water", readings=(NamedValue("main", Decimal("105")),)
                ),
            ))

        projected = NormalizedPeriodReader().get_utilities("2026-07")[-1]
        self.assertEqual(Decimal("131.50"), projected.billed)
        self.assertEqual(Decimal("0"), projected.paid)
        self.assertEqual(PaymentStatus.PREPAID, projected.payment_status)
        edited_lines = NormalizedPeriodReader().get_utility_details(
            "2026-07", "hot_water"
        ).lines
        self.assertEqual(Decimal("4"), edited_lines[0].quantity)
        self.assertEqual(Decimal("100.00"), edited_lines[0].amount)

    def test_builtin_service_uses_normalized_write_path(self):
        effective_period = default_entry_period()

        result = self.workflow.save(effective_period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("100.123456789")),
                NamedValue("day", Decimal("200.987654321")),
            ),
        ),))[0]

        self.assertEqual(Decimal("0.00"), result.total)
        details = NormalizedPeriodReader().get_utility_details(
            effective_period, "electricity"
        )
        self.assertEqual(
            [Decimal("100.123456789"), Decimal("200.987654321")],
            [item.value for item in details.readings],
        )

    def test_quantity_default_is_applied_by_command(self):
        self.catalog.save(UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "area", "Area", ChargeKind.QUANTITY,
                rates=(TariffRateDefinition("2026-01", Decimal("2")),),
            ),),
        ))
        with db.get_connection() as conn:
            component_id = conn.execute(
                "SELECT id FROM tariff_components WHERE service_key='hoa'"
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO quantity_defaults(component_id, value) VALUES (?, '42.5')",
                (component_id,),
            )
            conn.commit()

        result = self.workflow.save(
            "2026-07", (UtilityPeriodInput("hoa"),)
        )[0]

        self.assertEqual(Decimal("85.00"), result.total)
        with db.get_connection() as conn:
            stored = conn.execute("""
                SELECT cq.value FROM charge_quantities cq
                JOIN tariff_components tc ON tc.id = cq.component_id
                WHERE cq.period = '2026-07' AND tc.service_key = 'hoa'
            """).fetchone()[0]
        self.assertEqual("42.5", stored)

    def test_amend_requires_existing_period_and_rejects_archive_mutation(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Heating", billing_mode=BillingMode.BILLED_ONLY,
        ))
        with self.assertRaisesRegex(PeriodCalculationError, "Unknown period"):
            self.workflow.amend_period_inputs("2026-07", (
                UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("10"))),
            ))

        self.workflow.save("2026-06", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("10"))),
        ))
        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.amend_period_inputs("2026-06", (
                UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("20"))),
                UtilityPeriodInput("missing"),
            ))
        self.assertEqual(
            Decimal("10"),
            NormalizedPeriodReader().get_utility_details("2026-06", "heating").billed,
        )

    def test_save_cannot_overwrite_an_existing_archive_period(self):
        self.workflow.save("2026-06", (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("10")),
                NamedValue("day", Decimal("20")),
            ),
        ),))

        with self.assertRaisesRegex(PeriodCalculationError, "already exists"):
            self.workflow.save("2026-06", (UtilityPeriodInput(
                "electricity", readings=(
                    NamedValue("night", Decimal("99")),
                    NamedValue("day", Decimal("99")),
                ),
            ),))

        unchanged = NormalizedPeriodReader().get_utility_details(
            "2026-06", "electricity"
        )
        self.assertEqual(Decimal("10"), unchanged.readings[0].value)

    def test_delete_period_rejects_immutable_archive(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Heating", billing_mode=BillingMode.BILLED_ONLY,
        ))
        period = default_entry_period()
        self.workflow.save(period, (
            UtilityPeriodInput("electricity", readings=(
                NamedValue("night", Decimal("10")),
                NamedValue("day", Decimal("20")),
            )),
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("300"))),
        ))

        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.delete_period(period)

        self.assertIn(period, NormalizedPeriodReader().list_periods())
        with db.get_connection() as conn:
            self.assertEqual(2, conn.execute(
                "SELECT COUNT(*) FROM charges WHERE period = ?", (period,)
            ).fetchone()[0])

    def test_input_transaction_acquires_writer_lock_up_front(self):
        statements = []

        @contextmanager
        def traced_connections():
            with db.get_connection() as connection:
                connection.set_trace_callback(statements.append)
                yield connection

        workflow = SQLiteNormalizedPeriodWorkflow(traced_connections)
        period = default_entry_period()
        workflow.save(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("10")),
                NamedValue("day", Decimal("20")),
            ),
        ),))
        self.assertIn("BEGIN IMMEDIATE", statements)

    def test_delete_rejects_period_with_later_meter_history(self):
        period = default_entry_period()
        year, month = map(int, period.split("-"))
        later = f"{year + (month == 12):04d}-{1 if month == 12 else month + 1:02d}"
        self.workflow.save(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("10")), NamedValue("day", Decimal("20")),
            ),
        ),))
        self.workflow.save(later, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("11")), NamedValue("day", Decimal("21")),
            ),
        ),))

        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.delete_period(period)
        self.assertIn(period, NormalizedPeriodReader().list_periods())

        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.amend_period_inputs(period, (UtilityPeriodInput(
                "electricity", readings=(NamedValue("night", Decimal("99")),),
            ),))
        unchanged = NormalizedPeriodReader().get_utility_details(
            period, "electricity"
        )
        self.assertEqual(Decimal("10"), unchanged.readings[0].value)

    def test_delete_rejects_period_with_payment_ledger_history(self):
        period = default_entry_period()
        self.workflow.save(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("10")),
                NamedValue("day", Decimal("20")),
            ),
        ),))
        self.workflow.update_charges(period, payments=(PaymentUpdate(
            "electricity", Decimal("100"), PaymentStatus.PAID, "2026-07-22",
        ),))

        self.assertFalse(self.workflow.can_delete_period(period))
        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.delete_period(period)

    def test_legacy_backfilled_period_is_also_immutable(self):
        period = default_entry_period()
        with db.get_connection() as conn:
            conn.execute("DELETE FROM normalized_state WHERE key = 'authoritative'")
            conn.commit()
        db.import_legacy_reading({
            "period": period,
            "elec_night_reading": 10,
            "elec_day_reading": 20,
        })
        with db.get_connection() as conn:
            conn.execute("""
                INSERT INTO normalized_state(key, value) VALUES ('authoritative', '1')
            """)
            conn.commit()
        self.workflow.save(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("10")),
                NamedValue("day", Decimal("20")),
            ),
        ),))

        with self.assertRaisesRegex(PeriodCalculationError, "immutable"):
            self.workflow.delete_period(period)
        self.assertIn(period, NormalizedPeriodReader().list_periods())
        with db.get_connection() as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT 1 FROM readings WHERE period = ?", (period,)
            ).fetchone())

    def test_previous_reading_is_resolved_independently_per_channel(self):
        self.catalog.save(self._zoned_definition())
        # A migration may contain sparse historical rows even though new input
        # is now required to provide all configured channels.
        with db.get_connection() as conn:
            channel_ids = dict(conn.execute(
                "SELECT key, id FROM meter_channels WHERE service_key = 'zoned'"
            ))
            conn.executemany(
                "INSERT INTO periods(period) VALUES (?)",
                (("2026-05",), ("2026-06",)),
            )
            conn.executemany(
                "INSERT INTO meter_readings(period, channel_id, value) "
                "VALUES (?, ?, ?)",
                (
                    ("2026-05", channel_ids["day"], "10"),
                    ("2026-06", channel_ids["night"], "20"),
                ),
            )
            conn.commit()

        result = self.workflow.save("2026-07", (UtilityPeriodInput(
            "zoned", readings=(
                NamedValue("day", Decimal("12")),
                NamedValue("night", Decimal("23")),
            ),
        ),))[0]

        self.assertEqual(Decimal("5.00"), result.total)

    def test_batch_rolls_back_when_one_utility_has_no_tariff(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.catalog.save(UtilityDefinition(
            key="hoa", title="ОСББ", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Плата", ChargeKind.FIXED,
            ),),
        ))

        with self.assertRaisesRegex(PeriodCalculationError, "No tariff"):
            self.workflow.save("2026-07", (
                UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
                UtilityPeriodInput("hoa"),
            ))

        self.assertEqual((), NormalizedPeriodReader().get_utilities("2026-07"))

    def test_billed_only_charge_has_no_calculation_lines(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save("2026-07", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
        ))

        details = NormalizedPeriodReader().get_utility_details("2026-07", "heating")
        self.assertEqual((), details.lines)
        self.assertEqual(
            CalculationDetailsStatus.NOT_APPLICABLE,
            details.calculation_details,
        )

    def test_records_multiple_payments_atomically(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=5,
        ))
        self.catalog.save(UtilityDefinition(
            key="garbage_extra", title="Сміття", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=6,
        ))
        self.workflow.save("2026-07", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900.55"))),
            UtilityPeriodInput("garbage_extra", billed=AmountUpdate(Decimal("120.10"))),
        ))

        self.workflow.record_payments("2026-07", (
            PaymentUpdate("heating", Decimal("900.55"), PaymentStatus.PAID, "2026-07-10"),
            PaymentUpdate("garbage_extra", Decimal("120.10"), PaymentStatus.PAID, "2026-07-10"),
        ))

        projected = {
            item.key: item for item in NormalizedPeriodReader().get_utilities("2026-07")
        }
        self.assertEqual(Decimal("900.55"), projected["heating"].paid)
        self.assertEqual(Decimal("120.10"), projected["garbage_extra"].paid)
        self.assertEqual(PaymentStatus.PAID, projected["heating"].payment_status)

    def test_payment_batch_rolls_back_if_any_charge_is_unknown(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save("2026-07", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
        ))

        with self.assertRaisesRegex(PeriodCalculationError, "Unknown utility charge"):
            self.workflow.record_payments("2026-07", (
                PaymentUpdate("heating", Decimal("900"), PaymentStatus.PAID, "2026-07-10"),
                PaymentUpdate("missing", Decimal("1"), PaymentStatus.PAID, "2026-07-10"),
            ))

        heating = NormalizedPeriodReader().get_utilities("2026-07")[-1]
        self.assertEqual(Decimal("0"), heating.paid)

    def test_billed_and_payment_updates_are_atomic(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save(
            "2026-06",
            (UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),),
        )

        self.workflow.update_charges(
            "2026-06",
            billed_updates=(BilledUpdate("heating", Decimal("910.25")),),
            payments=(PaymentUpdate(
                "heating", Decimal("910.25"), PaymentStatus.PAID, "2026-07-15"
            ),),
        )

        heating = NormalizedPeriodReader().get_utility_details("2026-06", "heating")
        self.assertEqual(Decimal("910.25"), heating.billed)
        self.assertEqual(Decimal("910.25"), heating.paid)
        self.assertEqual(PaymentStatus.PAID, heating.payment_status)

    def test_charge_update_batch_rolls_back_on_unknown_utility(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save(
            "2026-06",
            (UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),),
        )

        with self.assertRaises(PeriodCalculationError):
            self.workflow.update_charges(
                "2026-06",
                billed_updates=(BilledUpdate("heating", Decimal("910")),),
                payments=(PaymentUpdate(
                    "missing", Decimal("1"), PaymentStatus.PAID, "2026-07-15"
                ),),
            )

        heating = NormalizedPeriodReader().get_utility_details("2026-06", "heating")
        self.assertEqual(Decimal("900"), heating.billed)
        self.assertEqual(Decimal("0"), heating.paid)
        self.assertEqual(PaymentStatus.UNPAID, heating.payment_status)

    def test_rejects_historical_reading_edit_and_rolls_back_batch(self):
        self.catalog.save(self._zoned_definition())
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save("2026-06", (
            UtilityPeriodInput("zoned", readings=(
                NamedValue("day", Decimal("10")),
                NamedValue("night", Decimal("20")),
            )),
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("800"))),
        ))
        self.workflow.save("2026-07", (
            UtilityPeriodInput("zoned", readings=(
                NamedValue("day", Decimal("12")),
                NamedValue("night", Decimal("23")),
            )),
        ))

        with self.assertRaisesRegex(PeriodCalculationError, "already exists"):
            self.workflow.save("2026-06", (
                UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
                UtilityPeriodInput("zoned", readings=(NamedValue("day", Decimal("11")),)),
            ))

        heating = {
            item.key: item for item in NormalizedPeriodReader().get_utilities("2026-06")
        }["heating"]
        self.assertEqual(Decimal("800"), heating.billed)

    def test_prepaid_payment_uses_zero_amount_without_date(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        ))
        self.workflow.save("2026-07", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
        ))

        self.workflow.record_payments("2026-07", (
            PaymentUpdate("heating", Decimal("0"), PaymentStatus.PREPAID),
        ))

        heating = NormalizedPeriodReader().get_utilities("2026-07")[-1]
        self.assertEqual(PaymentStatus.PREPAID, heating.payment_status)
        self.assertEqual(Decimal("0"), heating.paid)

    def test_retired_utility_remains_in_history_but_rejects_new_periods(self):
        heating = UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
        )
        self.catalog.save(heating)
        self.workflow.save("2026-07", (
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
        ))
        with self.assertRaisesRegex(ValueError, "unpaid charges"):
            self.catalog.save(UtilityDefinition(
                key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
                active=False,
            ))
        self.workflow.record_payments("2026-07", (PaymentUpdate(
            "heating", Decimal("0"), PaymentStatus.PREPAID,
        ),))
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
            active=False,
        ))

        historical = NormalizedPeriodReader().get_utilities("2026-07")
        self.assertEqual(["heating"], [item.key for item in historical])
        with self.assertRaisesRegex(PeriodCalculationError, "Unknown active utility"):
            self.workflow.save("2026-08", (
                UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("950"))),
            ))

    @staticmethod
    def _zoned_definition():
        return UtilityDefinition(
            key="zoned", title="Зони", billing_mode=BillingMode.METERED,
            channels=(
                MeterChannelDefinition("day", "Day", "kWh"),
                MeterChannelDefinition("night", "Night", "kWh"),
            ),
            components=(
                TariffComponentDefinition(
                    "day", "Day", ChargeKind.METERED, channel_key="day",
                    rates=(TariffRateDefinition("2026-01", Decimal("1")),),
                ),
                TariffComponentDefinition(
                    "night", "Night", ChargeKind.METERED, channel_key="night",
                    rates=(TariffRateDefinition("2026-01", Decimal("1")),),
                ),
            ),
        )


if __name__ == "__main__":
    unittest.main()
