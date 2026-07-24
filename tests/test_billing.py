import unittest
from decimal import Decimal

from core.billing import (
    BillingPlan,
    FixedCharge,
    MeteredCharge,
    UsageCharge,
    calculate_bill,
)


class BillingCalculationTests(unittest.TestCase):
    def test_supports_any_number_of_electricity_zones(self):
        plan = BillingPlan.from_lines(
            metered=[
                MeteredCharge("night", 120, 100, "2.16"),
                MeteredCharge("day", 250, 200, "4.32"),
                MeteredCharge("peak", 310, 300, "6.00"),
            ]
        )

        result = calculate_bill(plan)

        self.assertEqual(Decimal("319.20"), result.total)
        self.assertEqual(3, len(result.lines))

    def test_combines_metered_and_fixed_water_charges(self):
        plan = BillingPlan.from_lines(
            metered=[
                MeteredCharge("supply", "105.5", "100", "14.17"),
                MeteredCharge("drainage", "105.5", "100", "13.22"),
            ],
            fixed=[FixedCharge("subscription", "28.10")],
        )

        result = calculate_bill(plan)

        self.assertEqual(Decimal("178.75"), result.total)

    def test_flat_fee_needs_no_meter(self):
        result = calculate_bill(
            BillingPlan.from_lines(fixed=[FixedCharge("hoa", "550.00")])
        )

        self.assertEqual(Decimal("550.00"), result.total)

    def test_quantity_charge_supports_area_or_resident_tariffs(self):
        result = calculate_bill(BillingPlan.from_lines(
            usage=[UsageCharge("heating_by_area", "48.5", "32.25")],
        ))

        self.assertEqual(Decimal("1564.13"), result.total)

    def test_lines_use_half_up_rounding_and_reconcile_with_total(self):
        result = calculate_bill(BillingPlan.from_lines(
            usage=[UsageCharge("half_cent", 1, "2.675")],
            fixed=[FixedCharge("subscription", "1.005")],
        ))

        self.assertEqual([Decimal("2.68"), Decimal("1.01")], [line.amount for line in result.lines])
        self.assertEqual(sum(line.amount for line in result.lines), result.total)

    def test_missing_or_backwards_reading_has_zero_consumption(self):
        plan = BillingPlan.from_lines(
            metered=[
                MeteredCharge("missing", 100, None, 5),
                MeteredCharge("backwards", 90, 100, 5),
            ]
        )

        result = calculate_bill(plan)

        self.assertEqual(Decimal("0.00"), result.total)
        self.assertEqual([Decimal("0"), Decimal("0")], [line.consumption for line in result.lines])


if __name__ == "__main__":
    unittest.main()
