import unittest
from decimal import Decimal

from adapters.legacy_periods import (
    LegacyReadingMapping,
    LegacyServiceMapping,
    legacy_period_utilities,
)
from core.services import BillingMode, PaymentStatus


class LegacyPeriodAdapterTests(unittest.TestCase):
    def test_current_dashboard_services_are_projected_in_display_order(self):
        record = {
            "elec_night_reading": 120,
            "elec_day_reading": 250,
            "elec_calculated": 259.20,
            "elec_billed": 260.0,
            "elec_paid": 0.0,
            "elec_paid_status": 0,
        }

        utilities = legacy_period_utilities(record, {"electricity": "12345"})

        self.assertEqual(
            ["electricity", "gas", "gas_dist", "water", "garbage"],
            [utility.key for utility in utilities],
        )
        electricity = utilities[0]
        self.assertEqual("Показники: Ніч 120 | День 250", electricity.description)
        self.assertEqual("12345", electricity.account_number)
        self.assertEqual(Decimal("259.2"), electricity.calculated)

    def test_billed_only_service_requires_no_calculation_or_reading(self):
        heating = LegacyServiceMapping(
            key="heating",
            title="Теплопостачання",
            prefix="heating",
            account_key="heating",
            billing_mode=BillingMode.BILLED_ONLY,
            reading_caption="Сума з платіжки",
        )

        utility = legacy_period_utilities(
            {"heating_billed": 945.30, "heating_paid_status": 0},
            {"heating": "HEAT-1"},
            mappings=(heating,),
        )[0]

        self.assertEqual(BillingMode.BILLED_ONLY, utility.billing_mode)
        self.assertIsNone(utility.calculated)
        self.assertEqual(Decimal("945.3"), utility.billed)
        self.assertEqual(PaymentStatus.UNPAID, utility.payment_status)
        self.assertEqual("Сума з платіжки", utility.description)

    def test_definition_supports_arbitrary_meter_zone_count(self):
        electricity = LegacyServiceMapping(
            key="electricity",
            title="Електрика",
            prefix="elec",
            account_key="electricity",
            billing_mode=BillingMode.METERED,
            readings=tuple(
                LegacyReadingMapping(f"zone_{index}", f"Зона {index}")
                for index in range(1, 4)
            ),
            reading_caption="Показники:",
        )
        record = {"zone_1": 10, "zone_2": 20, "zone_3": 30}

        utility = legacy_period_utilities(record, {}, mappings=(electricity,))[0]

        self.assertEqual("Показники: Зона 1 10 | Зона 2 20 | Зона 3 30", utility.description)

    def test_all_current_services_preserve_legacy_dashboard_values(self):
        record = {
            "gas_reading": 101, "gas_calculated": 10, "gas_billed": 11,
            "gas_paid": 12, "gas_paid_status": 1,
            "gas_dist_volume": 70.66, "gas_dist_calculated": 20,
            "gas_dist_paid_status": 2,
            "water_reading": 55, "water_calculated": 30, "water_paid_status": 0,
            "garbage_calculated": 40, "garbage_paid_status": 0,
        }

        by_key = {
            item.key: item
            for item in legacy_period_utilities(record, {"gas": "G-1", "water": "W-1"})
        }

        self.assertEqual("Показник: 101", by_key["gas"].description)
        self.assertEqual("Обсяг: 70.66 м³", by_key["gas_dist"].description)
        self.assertEqual("Показник: 55", by_key["water"].description)
        self.assertEqual("Фіксований тариф", by_key["garbage"].description)
        self.assertEqual("G-1", by_key["gas_dist"].account_number)
        self.assertEqual(Decimal("11"), by_key["gas"].billed)
        self.assertEqual(Decimal("12"), by_key["gas"].paid)
        self.assertEqual(PaymentStatus.PAID, by_key["gas"].payment_status)
        self.assertEqual(PaymentStatus.PREPAID, by_key["gas_dist"].payment_status)


if __name__ == "__main__":
    unittest.main()
