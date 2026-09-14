from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Sequence


class SettlementStatus(Enum):
    NO_OBLIGATION = "no_obligation"
    OUTSTANDING = "outstanding"
    SETTLED = "settled"
    COVERED_BY_CREDIT = "covered_by_credit"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class AccountCharge:
    period: str
    amount: Decimal
    skipped: bool = False
    alternate_amounts: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class AccountPayment:
    period: str
    amount: Decimal


@dataclass(frozen=True)
class AccountAdjustment:
    period: str
    amount: Decimal


@dataclass(frozen=True)
class PeriodSettlement:
    period: str
    amount: Decimal
    payments: Decimal
    recorded_payments: Decimal
    credit_applied: Decimal
    balance_as_of_period: Decimal
    status: SettlementStatus


@dataclass(frozen=True)
class AccountSettlement:
    periods: tuple[PeriodSettlement, ...]
    balance: Decimal


@dataclass(frozen=True)
class AccountPeriodSettlementView:
    period: str
    account_key: str
    title: str
    account_number: str
    amount: Decimal
    recorded_payments: Decimal
    credit_applied: Decimal
    balance: Decimal
    status: SettlementStatus


@dataclass
class _PaymentLot:
    period: str
    available: Decimal
    is_adjustment: bool


def settle_account(
    charges: Sequence[AccountCharge],
    payments: Sequence[AccountPayment],
    adjustments: Sequence[AccountAdjustment] = (),
) -> AccountSettlement:
    """Settle one account chronologically, carrying credit into later periods."""
    payment_by_period: dict[str, Decimal] = {}
    for payment in payments:
        payment_by_period[payment.period] = (
            payment_by_period.get(payment.period, Decimal("0")) + payment.amount
        )
    ordered_charges = sorted(charges, key=lambda item: item.period)
    effective_amounts = tuple(
        _effective_obligation(
            charge, payment_by_period.get(charge.period, Decimal("0"))
        )
        for charge in ordered_charges
    )
    positive_adjustments = tuple(
        item for item in adjustments if item.amount > 0
    )
    payment_lots = sorted(
        (
            [
                _PaymentLot(payment.period, payment.amount, False)
                for payment in payments
            ]
            + [
                _PaymentLot(item.period, item.amount, True)
                for item in positive_adjustments
            ]
        ),
        key=lambda item: (item.period, item.is_adjustment),
    )
    negative_adjustments = sorted(
        (item for item in adjustments if item.amount < 0),
        key=lambda item: item.period,
    )
    negative_index = 0

    allocations: list[tuple[Decimal, Decimal, Decimal]] = []
    for charge, effective_amount in zip(ordered_charges, effective_amounts):
        while (
            negative_index < len(negative_adjustments)
            and negative_adjustments[negative_index].period <= charge.period
        ):
            debt_remaining = -negative_adjustments[negative_index].amount
            for lot in payment_lots:
                applied = min(lot.available, debt_remaining)
                if applied <= 0:
                    continue
                lot.available -= applied
                debt_remaining -= applied
            negative_index += 1
        remaining = effective_amount
        direct_payments = Decimal("0")
        credit_applied = Decimal("0")
        for lot in payment_lots:
            applied = min(lot.available, remaining)
            if applied <= 0:
                continue
            if lot.is_adjustment or lot.period < charge.period:
                credit_applied += applied
            else:
                direct_payments += applied
            remaining -= applied
            lot.available -= applied
        allocations.append((direct_payments, credit_applied, remaining))

    balance = Decimal("0")
    ordered_payments = sorted(payments, key=lambda item: item.period)
    ordered_adjustments = sorted(adjustments, key=lambda item: item.period)
    payment_index = 0
    adjustment_index = 0
    periods: list[PeriodSettlement] = []
    for charge, effective_amount, allocation in zip(
        ordered_charges, effective_amounts, allocations
    ):
        allocated_payments, credit_applied, remaining = allocation
        while (
            payment_index < len(ordered_payments)
            and ordered_payments[payment_index].period <= charge.period
        ):
            balance += ordered_payments[payment_index].amount
            payment_index += 1
        while (
            adjustment_index < len(ordered_adjustments)
            and ordered_adjustments[adjustment_index].period <= charge.period
        ):
            balance += ordered_adjustments[adjustment_index].amount
            adjustment_index += 1
        balance -= effective_amount
        if charge.skipped:
            status = SettlementStatus.SKIPPED
        elif effective_amount == 0:
            status = SettlementStatus.NO_OBLIGATION
        elif remaining > 0:
            status = SettlementStatus.OUTSTANDING
        elif credit_applied == effective_amount and allocated_payments == 0:
            status = SettlementStatus.COVERED_BY_CREDIT
        else:
            status = SettlementStatus.SETTLED
        periods.append(PeriodSettlement(
            charge.period,
            charge.amount,
            allocated_payments,
            payment_by_period.get(charge.period, Decimal("0")),
            credit_applied,
            balance,
            status,
        ))
    final_balance = sum(
        (payment.amount for payment in payments), Decimal("0")
    ) + sum(
        (adjustment.amount for adjustment in adjustments), Decimal("0")
    ) - sum(
        effective_amounts,
        Decimal("0"),
    )
    return AccountSettlement(tuple(periods), final_balance)


def _effective_obligation(charge: AccountCharge, payments: Decimal) -> Decimal:
    if charge.skipped:
        return Decimal("0")
    if payments in charge.alternate_amounts or payments == charge.amount:
        return payments
    return charge.amount
