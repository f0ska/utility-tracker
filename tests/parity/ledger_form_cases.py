from decimal import Decimal

from application.desktop_contract import (
    BalanceAdjustmentForm,
    BalanceAdjustmentItem,
    PaymentCancellationForm,
    PaymentCancellationItem,
)


def payment_cancellation_form() -> PaymentCancellationForm:
    return PaymentCancellationForm(
        "2026-06",
        "gas",
        "Газ",
        (
            PaymentCancellationItem(11, Decimal("100.00"), "2026-06-10"),
            PaymentCancellationItem(12, Decimal("50.25"), None),
        ),
    )


def balance_adjustment_form() -> BalanceAdjustmentForm:
    return BalanceAdjustmentForm(
        account_key="waste",
        account_title="Вивіз сміття",
        current_balance=Decimal("56.20"),
        effective_period="2026-06",
        adjustments=(
            BalanceAdjustmentItem(
                21,
                "2026-01",
                Decimal("100.00"),
                "Початкова переплата",
            ),
            BalanceAdjustmentItem(
                22,
                "2026-02",
                Decimal("-20.00"),
                "Уточнення боргу",
            ),
        ),
    )
