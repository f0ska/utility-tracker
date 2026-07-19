import unittest

from adapters.memory_repository import InMemoryUtilityRepository
from models import UtilityService


TARIFFS = {
    "electricity_day": 4.32,
    "electricity_night": 2.16,
    "gas": 7.95689,
    "gas_distribution": 1.848,
    "water_supply": 14.17,
    "water_drainage": 13.22,
    "water_subscription": 28.10,
    "garbage": 118.07,
}


class UtilityServiceTests(unittest.TestCase):
    def setUp(self):
        previous = {
            "period": "2026-05",
            "elec_day_reading": 200,
            "elec_night_reading": 100,
            "gas_reading": 100,
            "water_reading": 100,
        }
        self.repository = InMemoryUtilityRepository([previous], TARIFFS)
        self.service = UtilityService(self.repository)

    def test_register_readings_calculates_and_persists_period(self):
        result = self.service.register_readings(
            "2026-06", elec_day=250, elec_night=120,
            gas=105.5, water=105.5, gas_dist_volume=70.66,
        )

        persisted = self.repository.get_period("2026-06")
        self.assertEqual(259.20, result["elec_calculated"])
        self.assertEqual(178.75, persisted["water_calculated"])
        self.assertEqual(0, persisted["water_paid_status"])

    def test_missing_distribution_quantity_does_not_read_legacy_tariff_default(self):
        self.service.register_readings(
            "2026-06", elec_day=250, elec_night=120,
            gas=105.5, water=105.5, gas_dist_volume=None,
        )

        self.assertIsNone(
            self.repository.get_period("2026-06")["gas_dist_volume"]
        )

    def test_tariff_recalculation_uses_repository_seam(self):
        self.service.register_readings(
            "2026-06", elec_day=250, elec_night=120,
            gas=105.5, water=105.5, gas_dist_volume=70.66,
        )

        self.service.update_single_tariff_and_recalculate("garbage", 150.0)

        persisted = self.repository.get_period("2026-06")
        self.assertEqual(150.0, self.repository.get_tariffs()["garbage"])
        self.assertEqual(150.0, persisted["garbage_calculated"])

    def test_unknown_tariff_is_rejected_before_reaching_repository(self):
        before = self.repository.get_tariffs()

        self.service.update_single_tariff_and_recalculate("unknown", 123.0)

        self.assertEqual(before, self.repository.get_tariffs())


if __name__ == "__main__":
    unittest.main()
