import sqlite3
import tempfile
import unittest
from pathlib import Path

import db
from application import build_application_services
from core.catalog import UtilityDefinition
from core.services import BillingMode
from adapters.sqlite_catalog import SQLiteUtilityCatalog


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
