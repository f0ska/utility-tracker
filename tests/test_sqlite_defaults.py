import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import ChargeKind, TariffComponentDefinition, UtilityDefinition
from core.defaults import QuantityDefaultUpdate
from core.period_workflow import PeriodCalculationError
from core.services import BillingMode


class SQLiteQuantityDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "defaults.sqlite3"
        db.init_db()
        self.defaults = SQLiteQuantityDefaults()

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_fresh_database_backfills_legacy_distribution_volume(self):
        self.assertEqual(
            Decimal("70.66"),
            self.defaults.list()[("gas_dist", "distribution")],
        )

    def test_batch_is_atomic_and_accepts_exact_decimal(self):
        self.defaults.save((QuantityDefaultUpdate(
            "gas_dist", "distribution", Decimal("71.125")
        ),))
        with self.assertRaises(PeriodCalculationError):
            self.defaults.save((
                QuantityDefaultUpdate(
                    "gas_dist", "distribution", Decimal("72")
                ),
                QuantityDefaultUpdate("gas_dist", "missing", Decimal("1")),
            ))

        self.assertEqual(
            Decimal("71.125"),
            self.defaults.list()[("gas_dist", "distribution")],
        )

    def test_default_freezes_component_and_is_hidden_while_service_retired(self):
        catalog = SQLiteUtilityCatalog()
        definition = UtilityDefinition(
            key="building", title="Будинок", billing_mode=BillingMode.METERED,
            components=(TariffComponentDefinition(
                "area", "Площа", ChargeKind.QUANTITY, unit="м²",
            ),),
        )
        catalog.save(definition)
        self.defaults.save((QuantityDefaultUpdate(
            "building", "area", Decimal("52.5")
        ),))

        with self.assertRaisesRegex(ValueError, "historically referenced component"):
            catalog.save(UtilityDefinition(
                key="building", title="Будинок", billing_mode=BillingMode.FIXED,
            ))

        catalog.save(UtilityDefinition(
            key="building", title="Будинок", billing_mode=BillingMode.METERED,
            active=False, components=definition.components,
        ))
        self.assertNotIn(("building", "area"), self.defaults.list())


if __name__ == "__main__":
    unittest.main()
