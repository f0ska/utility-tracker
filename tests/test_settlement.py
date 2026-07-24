import unittest
from decimal import Decimal

from core.settlement import (
    AccountAdjustment,
    AccountCharge,
    AccountPayment,
    SettlementStatus,
    settle_account,
)


class AccountSettlementTests(unittest.TestCase):
    def test_overpayment_covers_next_period_and_keeps_remainder(self):
        result = settle_account(
            charges=(
                AccountCharge("2026-06", Decimal("100")),
                AccountCharge("2026-07", Decimal("40")),
            ),
            payments=(
                AccountPayment("2026-06", Decimal("150")),
            ),
        )

        june, july = result.periods
        self.assertEqual(SettlementStatus.SETTLED, june.status)
        self.assertEqual(Decimal("150"), june.recorded_payments)
        self.assertEqual(Decimal("50"), june.balance_as_of_period)
        self.assertEqual(SettlementStatus.COVERED_BY_CREDIT, july.status)
        self.assertEqual(Decimal("40"), july.credit_applied)
        self.assertEqual(Decimal("10"), july.balance_as_of_period)
        self.assertEqual(Decimal("10"), result.balance)

    def test_skip_does_not_create_or_consume_money(self):
        result = settle_account(
            charges=(
                AccountCharge("2026-06", Decimal("100")),
                AccountCharge("2026-07", Decimal("40"), skipped=True),
            ),
            payments=(AccountPayment("2026-06", Decimal("150")),),
        )

        july = result.periods[1]
        self.assertEqual(SettlementStatus.SKIPPED, july.status)
        self.assertEqual(Decimal("0"), july.credit_applied)
        self.assertEqual(Decimal("50"), july.balance_as_of_period)
        self.assertEqual(Decimal("50"), result.balance)

    def test_later_payment_settles_oldest_debt_first(self):
        result = settle_account(
            charges=(
                AccountCharge("2026-06", Decimal("100")),
                AccountCharge("2026-07", Decimal("40")),
            ),
            payments=(AccountPayment("2026-07", Decimal("120")),),
        )

        june, july = result.periods
        self.assertEqual(SettlementStatus.SETTLED, june.status)
        self.assertEqual(Decimal("100"), june.payments)
        self.assertEqual(Decimal("0"), june.recorded_payments)
        self.assertEqual(Decimal("-100"), june.balance_as_of_period)
        self.assertEqual(SettlementStatus.OUTSTANDING, july.status)
        self.assertEqual(Decimal("20"), july.payments)
        self.assertEqual(Decimal("120"), july.recorded_payments)
        self.assertEqual(Decimal("-20"), july.balance_as_of_period)
        self.assertEqual(Decimal("-20"), result.balance)

    def test_credit_before_first_charge_is_included_in_balance(self):
        result = settle_account(
            charges=(AccountCharge("2026-07", Decimal("40")),),
            payments=(AccountPayment("2026-06", Decimal("50")),),
        )

        july = result.periods[0]
        self.assertEqual(SettlementStatus.COVERED_BY_CREDIT, july.status)
        self.assertEqual(Decimal("40"), july.credit_applied)
        self.assertEqual(Decimal("10"), july.balance_as_of_period)
        self.assertEqual(Decimal("10"), result.balance)

    def test_zero_charge_has_no_obligation_instead_of_credit_coverage(self):
        result = settle_account(
            charges=(AccountCharge("2026-07", Decimal("0")),),
            payments=(),
        )

        self.assertEqual(
            SettlementStatus.NO_OBLIGATION, result.periods[0].status
        )

    def test_opening_credit_covers_later_short_payment(self):
        result = settle_account(
            charges=(
                AccountCharge("2025-12", Decimal("290.40")),
                AccountCharge("2026-01", Decimal("261.30")),
            ),
            payments=(
                AccountPayment("2025-12", Decimal("290.40")),
                AccountPayment("2026-01", Decimal("205.10")),
            ),
            adjustments=(
                AccountAdjustment("2025-12", Decimal("56.20")),
            ),
        )

        self.assertEqual(SettlementStatus.SETTLED, result.periods[0].status)
        self.assertEqual(
            SettlementStatus.SETTLED, result.periods[1].status
        )
        self.assertEqual(Decimal("205.10"), result.periods[1].payments)
        self.assertEqual(Decimal("56.20"), result.periods[1].credit_applied)
        self.assertEqual(Decimal("0.00"), result.balance)

    def test_opening_debt_consumes_payment_before_same_period_credit(self):
        result = settle_account(
            charges=(AccountCharge("2026-01", Decimal("100")),),
            payments=(AccountPayment("2026-01", Decimal("80")),),
            adjustments=(
                AccountAdjustment("2026-01", Decimal("50")),
                AccountAdjustment("2026-01", Decimal("-30")),
            ),
        )

        january = result.periods[0]
        self.assertEqual(SettlementStatus.SETTLED, january.status)
        self.assertEqual(Decimal("50"), january.payments)
        self.assertEqual(Decimal("50"), january.credit_applied)
        self.assertEqual(Decimal("80"), january.recorded_payments)
        self.assertEqual(Decimal("0"), result.balance)

    def test_opening_debt_is_settled_before_period_charge(self):
        result = settle_account(
            charges=(AccountCharge("2026-01", Decimal("100")),),
            payments=(AccountPayment("2026-01", Decimal("100")),),
            adjustments=(AccountAdjustment("2026-01", Decimal("-30")),),
        )

        january = result.periods[0]
        self.assertEqual(SettlementStatus.OUTSTANDING, january.status)
        self.assertEqual(Decimal("70"), january.payments)
        self.assertEqual(Decimal("-30"), january.balance_as_of_period)
        self.assertEqual(Decimal("-30"), result.balance)


if __name__ == "__main__":
    unittest.main()
