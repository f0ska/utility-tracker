import unittest
from decimal import Decimal

from core.payments import PaymentAmountChoice, PaymentOptions, choose_payment_amount
from core.period_workflow import PeriodCalculationError


class PaymentChoiceTests(unittest.TestCase):
    def test_selects_each_available_amount(self):
        options = PaymentOptions(
            Decimal("100.10"), Decimal("105.20"), Decimal("5.30")
        )
        self.assertEqual(
            Decimal("5.30"),
            choose_payment_amount(options, PaymentAmountChoice.OUTSTANDING),
        )
        self.assertEqual(
            Decimal("100.10"),
            choose_payment_amount(options, PaymentAmountChoice.CALCULATED),
        )
        self.assertEqual(
            Decimal("105.20"),
            choose_payment_amount(options, PaymentAmountChoice.BILLED),
        )
        self.assertEqual(
            Decimal("99.99"),
            choose_payment_amount(
                options, PaymentAmountChoice.CUSTOM, Decimal("99.99")
            ),
        )

    def test_rejects_unavailable_or_invalid_amount(self):
        with self.assertRaisesRegex(PeriodCalculationError, "unavailable"):
            choose_payment_amount(
                PaymentOptions(None, None), PaymentAmountChoice.CALCULATED,
            )
        with self.assertRaisesRegex(PeriodCalculationError, "non-negative"):
            choose_payment_amount(
                PaymentOptions(None, None), PaymentAmountChoice.CUSTOM,
                Decimal("-1"),
            )


if __name__ == "__main__":
    unittest.main()
