import tempfile
import unittest
from pathlib import Path

import db
from adapters.memory_repository import InMemoryUtilityRepository
from adapters.sqlite_repository import SQLiteUtilityRepository


class RepositoryContractTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def repositories(self):
        yield "memory", InMemoryUtilityRepository(tariffs={"garbage": 100.0})

        db.DB_PATH = Path(self._temp_dir.name) / "contract.sqlite3"
        db.init_db()
        yield "sqlite", SQLiteUtilityRepository()

    def test_period_storage_previous_lookup_and_unpaid_query(self):
        for name, repository in self.repositories():
            with self.subTest(adapter=name):
                paid = {
                    "period": "2026-05",
                    "elec_paid_status": 1,
                    "gas_paid_status": 1,
                    "gas_dist_paid_status": 1,
                    "water_paid_status": 1,
                    "garbage_paid_status": 1,
                }
                unpaid = dict(paid, period="2026-06", water_paid_status=0)

                repository.save_period(paid)
                repository.save_period(unpaid)

                self.assertEqual("2026-05", repository.get_previous_period("2026-06")["period"])
                self.assertEqual("2026-06", repository.get_period("2026-06")["period"])
                self.assertEqual(["2026-06"], [item["period"] for item in repository.get_unpaid_periods()])

    def test_existing_tariff_can_be_updated(self):
        for name, repository in self.repositories():
            with self.subTest(adapter=name):
                repository.update_tariff("garbage", 150.0)
                self.assertEqual(150.0, repository.get_tariffs()["garbage"])


if __name__ == "__main__":
    unittest.main()
