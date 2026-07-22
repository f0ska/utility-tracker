import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from application import build_application_services
from core.catalog import UtilityDefinition
from core.services import BillingMode
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.tariff_settings import TariffSettingKind
from db_migrations import default_entry_period


class ApplicationServicesTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "application.sqlite3"
        db.DB_PATH = self.path
        db.init_db()

        def connections():
            connection = sqlite3.connect(self.path)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        self.services = build_application_services(connections)

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_tariff_orchestration_updates_normalized_storage_only(self):
        period = default_entry_period()
        setting = next(
            item for item in self.services.tariff_settings(period)
            if item.kind is TariffSettingKind.RATE
            and item.service_key == "electricity"
            and item.component_key == "day"
        )

        self.services.save_tariff_changes(
            ((setting, Decimal("9.25")),), period, False,
        )

        refreshed = next(
            item for item in self.services.tariff_settings(period)
            if item.service_key == "electricity" and item.component_key == "day"
        )
        self.assertEqual(Decimal("9.25"), refreshed.value)
        with db.get_connection() as conn:
            legacy = conn.execute(
                "SELECT value FROM tariffs WHERE service_name='electricity_day'"
            ).fetchone()[0]
        self.assertEqual(4.32, legacy)

    def test_custom_service_account_appears_automatically(self):
        SQLiteUtilityCatalog().save(UtilityDefinition(
            key="heating", title="Опалення", billing_mode=BillingMode.BILLED_ONLY,
            account_key="heating_account", sort_order=20,
        ))

        accounts = {item.key: item for item in self.services.accounts()}
        self.assertIn("heating_account", accounts)
        self.assertEqual("Опалення", accounts["heating_account"].title)

        self.services.save_accounts({"heating_account": " H-42 "})
        refreshed = {item.key: item for item in self.services.accounts()}
        self.assertEqual("H-42", refreshed["heating_account"].account_number)


if __name__ == "__main__":
    unittest.main()
