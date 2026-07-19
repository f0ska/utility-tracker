import unittest

from models import UtilityCalculator


class LegacyCalculatorAdapterTests(unittest.TestCase):
    def test_current_utility_calculations_delegate_without_shape_changes(self):
        self.assertEqual(259.20, UtilityCalculator.calculate_electricity(250, 120, 200, 100, 4.32, 2.16))
        self.assertEqual(43.76, UtilityCalculator.calculate_gas(105.5, 100, 7.95689))
        self.assertEqual(130.58, UtilityCalculator.calculate_gas_distribution(70.66, 1.848))
        self.assertEqual(178.75, UtilityCalculator.calculate_water(105.5, 100, 14.17, 13.22, 28.10))
        self.assertEqual(118.07, UtilityCalculator.calculate_garbage(118.07))

    def test_first_electricity_reading_has_zero_consumption(self):
        self.assertEqual(0.0, UtilityCalculator.calculate_electricity(250, 120, None, None, 4.32, 2.16))

    def test_water_without_previous_reading_suppresses_subscription(self):
        self.assertEqual(0.0, UtilityCalculator.calculate_water(105.5, None, 14.17, 13.22, 28.10))

    def test_money_now_uses_explicit_commercial_rounding(self):
        self.assertEqual(2.68, UtilityCalculator.calculate_gas(1, 0, 2.675))

    def test_calculate_all_is_pure_and_accepts_previous_data(self):
        current = {
            "elec_day_reading": 250,
            "elec_night_reading": 120,
            "elec_day_tariff": 4.32,
            "elec_night_tariff": 2.16,
            "gas_reading": 105.5,
            "gas_tariff": 7.95689,
            "gas_dist_volume": 70.66,
            "gas_dist_tariff": 1.848,
            "water_reading": 105.5,
            "water_supply_tariff": 14.17,
            "water_drainage_tariff": 13.22,
            "water_sub_tariff": 28.10,
            "garbage_tariff": 118.07,
        }
        previous = {
            "elec_day_reading": 200,
            "elec_night_reading": 100,
            "gas_reading": 100,
            "water_reading": 100,
        }

        result = UtilityCalculator.calculate_all(current, previous)

        self.assertNotIn("elec_calculated", current)
        self.assertEqual(259.20, result["elec_calculated"])
        self.assertEqual(43.76, result["gas_calculated"])
        self.assertEqual(178.75, result["water_calculated"])


if __name__ == "__main__":
    unittest.main()
