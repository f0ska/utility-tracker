import unittest
from decimal import Decimal

from presentation.formatting import format_decimal


class DecimalFormattingTests(unittest.TestCase):
    def test_preserves_fractional_meter_reading_without_rounding(self):
        self.assertEqual("105.5", format_decimal(Decimal("105.500")))
        self.assertEqual("104.5", format_decimal(Decimal("104.5")))

    def test_formats_whole_decimal_without_fractional_suffix(self):
        self.assertEqual("120", format_decimal(Decimal("120.000")))


if __name__ == "__main__":
    unittest.main()
