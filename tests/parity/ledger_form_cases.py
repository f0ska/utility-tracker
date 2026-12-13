from decimal import Decimal

from application.desktop.contract import (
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
