from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from core.period_workflow import PeriodCalculationError


class PaymentAmountChoice(Enum):
    OUTSTANDING = "outstanding"
    CALCULATED = "calculated"
    BILLED = "billed"
    CUSTOM = "custom"


@dataclass(frozen=True)
class PaymentOptions:
    calculated: Decimal | None
    billed: Decimal | None
    outstanding: Decimal | None = None


def choose_payment_amount(
    options: PaymentOptions,
    choice: PaymentAmountChoice,
    custom_amount: Decimal | None = None,
) -> Decimal:
    if choice is PaymentAmountChoice.OUTSTANDING:
        amount = options.outstanding
    elif choice is PaymentAmountChoice.CALCULATED:
        amount = options.calculated
    elif choice is PaymentAmountChoice.BILLED:
        amount = options.billed
    elif choice is PaymentAmountChoice.CUSTOM:
        amount = custom_amount
    else:
        raise PeriodCalculationError("Unknown payment amount choice")
    if amount is None:
        raise PeriodCalculationError(
            f"Payment amount is unavailable for choice: {choice.value}"
        )
    if not amount.is_finite() or amount < 0:
        raise PeriodCalculationError("Payment amount must be finite and non-negative")
    return amount
