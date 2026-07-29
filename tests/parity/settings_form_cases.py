from decimal import Decimal

from application.desktop_contract import (
    AccountForm,
    DecimalField,
    TariffForm,
    TextField,
)


def tariff_form() -> TariffForm:
    return TariffForm(
        "2026-07",
        (
            DecimalField(
                "gas.rate",
                "Газ",
                "грн/м³",
                Decimal("7.95689"),
                True,
                True,
            ),
            DecimalField(
                "hoa.area",
                "Площа",
                "м²",
                None,
                False,
                True,
            ),
            DecimalField(
                "legacy.locked",
                "Старий тариф",
                "грн",
                Decimal("3.00"),
                True,
                False,
                "Поле заблоковане",
            ),
        ),
    )


def account_form() -> AccountForm:
    return AccountForm((
        TextField(
            "account.gas_supply",
            "Газ (Споживання)",
            "SUPPLY-123",
            "gas_supply",
        ),
        TextField(
            "account.gas_distribution",
            "Газ (Розподіл)",
            "DIST-456",
            "gas_distribution",
        ),
    ))
