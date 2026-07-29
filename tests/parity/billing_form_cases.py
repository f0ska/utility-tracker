from decimal import Decimal

from application.desktop_contract import (
    BilledForm,
    DecimalField,
    PaymentChoiceOption,
    PaymentForm,
)
from core.payments import PaymentAmountChoice


def billed_form(editable: bool = True) -> BilledForm:
    return BilledForm(
        "2026-06",
        "water",
        "Водоканал",
        DecimalField(
            "billed.amount",
            "Сума, нарахована компанією",
            "грн",
            Decimal("210.75"),
            True,
            editable,
            None if editable else "Заблоковано",
        ),
    )


def payment_form() -> PaymentForm:
    return PaymentForm(
        period="2026-06",
        service_key="gas",
        utility_title="Газ",
        options=(
            PaymentChoiceOption(
                PaymentAmountChoice.OUTSTANDING,
                "Залишок боргу",
                None,
                False,
                False,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.CALCULATED,
                "Розрахована",
                Decimal("295.30"),
                True,
                True,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.BILLED,
                "Нарахована",
                Decimal("280.00"),
                True,
                False,
                False,
            ),
            PaymentChoiceOption(
                PaymentAmountChoice.CUSTOM,
                "Інша сума",
                None,
                True,
                False,
                True,
            ),
        ),
        custom_amount=DecimalField(
            "payment.custom_amount",
            "Інша сума",
            "грн",
            None,
            True,
            True,
        ),
    )
