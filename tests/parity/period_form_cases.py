from decimal import Decimal

from application.desktop.contract import (
    DecimalField,
    PeriodForm,
    PeriodFormMode,
    UtilityFieldGroup,
)


def period_form(
    mode: PeriodFormMode = PeriodFormMode.AMEND,
    period: str = "2026-06",
) -> PeriodForm:
    return PeriodForm(
        period=period,
        mode=mode,
        groups=(
            UtilityFieldGroup(
                service_key="electricity",
                title="Електрика",
                fields=(
                    DecimalField(
                        "electricity.reading.night",
                        "Ніч",
                        "кВт·год",
                        Decimal("4210"),
                        True,
                        True,
                    ),
                    DecimalField(
                        "electricity.reading.day",
                        "День",
                        "кВт·год",
                        Decimal("10450"),
                        True,
                        False,
                        "Період уже оплачено",
                    ),
                ),
                can_edit=True,
            ),
            UtilityFieldGroup(
                service_key="gas_dist",
                title="Газ (Розподіл)",
                fields=(
                    DecimalField(
                        "gas_dist.quantity.distribution",
                        "Розподіл",
                        "м³",
                        None,
                        True,
                        True,
                    ),
                ),
                can_edit=True,
            ),
        ),
    )
