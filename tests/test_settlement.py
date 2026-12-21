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
    def test_company_billed_alternative_settles_without_changing_display_amount(self):
        result = settle_account(
            charges=(
                AccountCharge(
                    "2026-08",
                    Decimal("456.14"),
                    alternate_amounts=(Decimal("456.12"),),
                ),
            ),
            payments=(AccountPayment("2026-08", Decimal("456.12")),),
        )

        august = result.periods[0]
        self.assertEqual(Decimal("456.14"), august.amount)
        self.assertEqual(Decimal("456.12"), august.payments)
        self.assertEqual(SettlementStatus.SETTLED, august.status)
        self.assertEqual(Decimal("0"), august.balance_as_of_period)
        self.assertEqual(Decimal("0"), result.balance)

    def test_only_exact_legitimate_payment_totals_change_obligation(self):
        for payment, status, balance in (
            (Decimal("456.11"), SettlementStatus.OUTSTANDING, Decimal("-0.03")),
            (Decimal("456.14"), SettlementStatus.SETTLED, Decimal("0")),
        ):
            with self.subTest(payment=payment):
                result = settle_account(
                    charges=(
                        AccountCharge(
                            "2026-08",
                            Decimal("456.14"),
                            alternate_amounts=(Decimal("456.12"),),
                        ),
                    ),
                    payments=(AccountPayment("2026-08", payment),),
                )

                august = result.periods[0]
                self.assertEqual(Decimal("456.14"), august.amount)
                self.assertEqual(status, august.status)
                self.assertEqual(balance, august.balance_as_of_period)
                self.assertEqual(balance, result.balance)

    def test_higher_alternative_requires_an_exact_same_period_payment(self):
        for payment, expected_payments, balance in (
            (Decimal("120"), Decimal("120"), Decimal("0")),
            (Decimal("130"), Decimal("100"), Decimal("30")),
        ):
            with self.subTest(payment=payment):
                result = settle_account(
                    charges=(
                        AccountCharge(
                            "2026-08",
                            Decimal("100"),
                            alternate_amounts=(Decimal("120"),),
                        ),
                    ),
                    payments=(AccountPayment("2026-08", payment),),
                )

                august = result.periods[0]
                self.assertEqual(Decimal("100"), august.amount)
                self.assertEqual(SettlementStatus.SETTLED, august.status)
                self.assertEqual(expected_payments, august.payments)
                self.assertEqual(balance, august.balance_as_of_period)
                self.assertEqual(balance, result.balance)

    def test_later_period_payment_stays_direct_after_alternate_settlement(self):
        result = settle_account(
            charges=(
                AccountCharge(
                    "2026-08", Decimal("100"),
                    alternate_amounts=(Decimal("90"),),
                ),
                AccountCharge("2026-09", Decimal("40")),
            ),
            payments=(
                AccountPayment("2026-08", Decimal("90")),
                AccountPayment("2026-09", Decimal("40")),
            ),
        )

        august, september = result.periods
        self.assertEqual(SettlementStatus.SETTLED, august.status)
        self.assertEqual(Decimal("90"), august.payments)
        self.assertEqual(SettlementStatus.SETTLED, september.status)
        self.assertEqual(Decimal("40"), september.payments)
        self.assertEqual(Decimal("0"), result.balance)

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

    def test_later_charge_payment_matches_source_with_separate_cash_timing(self):
        charges = (
            AccountCharge("2026-02", Decimal(100), alternate_amounts=(Decimal(90), Decimal(110))),
            AccountCharge("2026-03", Decimal(20)),
            AccountCharge("2026-04", Decimal(120), alternate_amounts=(Decimal(90), Decimal(110))),
        )
        for alternate in (90, 110):
            with self.subTest(alternate=alternate):
                payments = (
                    AccountPayment("2026-04", Decimal(40), "2026-02"),
                    AccountPayment("2026-04", Decimal(alternate - 40), "2026-02"),
                )
                february, march, april = settle_account(charges, payments).periods
                self.assertEqual(february.balance_as_of_period, Decimal(-100))
                self.assertEqual(february.recorded_payments, Decimal(0))
                self.assertEqual(february.status, SettlementStatus.SETTLED)
                self.assertEqual(february.outstanding_through_period, Decimal(0))
                self.assertEqual(march.balance_as_of_period, Decimal(-120))
                self.assertEqual(april.recorded_payments, Decimal(alternate))
                self.assertEqual(april.balance_as_of_period, Decimal(-140))
                self.assertEqual(april.outstanding_through_period, Decimal(140))

    def test_later_partial_payment_allocates_to_older_debt_first(self):
        charges = (
            AccountCharge("2026-01", Decimal(20)),
            AccountCharge("2026-02", Decimal(100), alternate_amounts=(Decimal(90),)),
        )
        payments = (AccountPayment("2026-04", Decimal(40), "2026-02"),)
        result = settle_account(charges, payments)
        january, february = result.periods
        self.assertEqual(january.payments, Decimal(20))
        self.assertEqual(february.payments, Decimal(20))
        self.assertEqual(february.balance_as_of_period, Decimal(-120))
        self.assertEqual(february.outstanding_through_period, Decimal(80))
        self.assertEqual(result.balance, Decimal(-80))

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
