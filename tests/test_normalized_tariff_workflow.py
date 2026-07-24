import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.period_workflow import (
    BilledUpdate,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode
from core.settlement import SettlementStatus
from core.tariff_workflow import RateUpdate


class NormalizedTariffWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "tariffs.sqlite3"
        db.init_db()
        self.catalog = SQLiteUtilityCatalog()
        self.periods = SQLiteNormalizedPeriodWorkflow()
        self.ledger = SQLiteAccountLedger()
        self.tariffs = SQLiteNormalizedTariffWorkflow()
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

    def test_recalculates_all_charges_and_preserves_payment_facts(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        self.periods.save("2026-07", (UtilityPeriodInput("hoa"),))
        self.periods.update_charges(
            "2026-06",
            billed_updates=(BilledUpdate("hoa", Decimal("105")),),
        )
        self.ledger.append_payment(
            "2026-07", "hoa", Decimal("100"), "2026-07-15",
        )

        self.tariffs.apply((RateUpdate(
            "hoa", "monthly", "2026-01", Decimal("120")
        ),), recalculate_charges=True)

        reader = NormalizedPeriodReader()
        june = reader.get_utility_details("2026-06", "hoa")
        july = reader.get_utility_details("2026-07", "hoa")
        assert june is not None
        assert july is not None
        self.assertEqual(Decimal("120.00"), june.calculated)
        self.assertEqual(Decimal("105"), june.billed)
        self.assertEqual(Decimal("120.00"), july.calculated)
        settlement = self.ledger.get("hoa")
        self.assertEqual(SettlementStatus.OUTSTANDING, settlement.periods[-1].status)
        self.assertEqual(Decimal("-125.00"), settlement.balance)

    def test_invalid_batch_rolls_back_rate_and_recalculation(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))

        with self.assertRaises(PeriodCalculationError):
            self.tariffs.apply((
                RateUpdate("hoa", "monthly", "2026-01", Decimal("120")),
                RateUpdate("hoa", "missing", "2026-01", Decimal("5")),
            ), recalculate_charges=True)

        details = NormalizedPeriodReader().get_utility_details("2026-06", "hoa")
        definition = self.catalog.get("hoa")
        assert details is not None
        assert definition is not None
        self.assertEqual(Decimal("100.00"), details.calculated)
        self.assertEqual(Decimal("100"), definition.components[0].rates[0].value)

    def test_builtin_tariff_updates_normalized_history_only(self):
        self.tariffs.apply((RateUpdate(
            "electricity", "day", "2026-07", Decimal("5")
        ),))

        electricity = self.catalog.get("electricity")
        assert electricity is not None
        day = next(item for item in electricity.components if item.key == "day")
        self.assertEqual(Decimal("5"), day.rates[-1].value)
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
        self.assertEqual(Decimal("5"), day_after_legacy_write.rates[-1].value)

    def test_null_gap_is_stored_without_recalc_but_rolls_back_failed_recalc(self):
        self.periods.save("2026-06", (UtilityPeriodInput("hoa"),))
        gap = RateUpdate("hoa", "monthly", "2026-01", None)

        with self.assertRaisesRegex(PeriodCalculationError, "unavailable"):
            self.tariffs.apply((gap,), recalculate_charges=True)
        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertEqual(
            Decimal("100"), definition.components[0].rates[0].value
        )

        self.tariffs.apply((gap,), recalculate_charges=False)
        definition = self.catalog.get("hoa")
        assert definition is not None
        self.assertIsNone(definition.components[0].rates[0].value)


if __name__ == "__main__":
    unittest.main()
