from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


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


@dataclass(frozen=True)
class AccountPayment:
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


def settle_account(charges, payments):
    """Settle one account chronologically, carrying credit into later periods."""
    payment_by_period = {}
    for payment in payments:
        payment_by_period[payment.period] = (
            payment_by_period.get(payment.period, Decimal("0")) + payment.amount
        )
    ordered_charges = sorted(charges, key=lambda item: item.period)
    payment_lots = [
        [payment.period, payment.amount]
        for payment in sorted(payments, key=lambda item: item.period)
    ]

    allocations = []
    for charge in ordered_charges:
        remaining = Decimal("0") if charge.skipped else charge.amount
        direct_payments = Decimal("0")
        credit_applied = Decimal("0")
        for lot in payment_lots:
            payment_period, available = lot
            applied = min(available, remaining)
            if applied <= 0:
                continue
            if payment_period < charge.period:
                credit_applied += applied
            else:
                direct_payments += applied
            remaining -= applied
            lot[1] -= applied
        allocations.append((direct_payments, credit_applied, remaining))

    balance = Decimal("0")
    ordered_payments = sorted(payments, key=lambda item: item.period)
    payment_index = 0
    periods = []
    for charge, allocation in zip(ordered_charges, allocations):
        effective_amount = Decimal("0") if charge.skipped else charge.amount
        allocated_payments, credit_applied, remaining = allocation
        while (
            payment_index < len(ordered_payments)
            and ordered_payments[payment_index].period <= charge.period
        ):
            balance += ordered_payments[payment_index].amount
            payment_index += 1
        balance -= effective_amount
        if charge.skipped:
            status = SettlementStatus.SKIPPED
        elif charge.amount == 0:
            status = SettlementStatus.NO_OBLIGATION
        elif remaining > 0:
            status = SettlementStatus.OUTSTANDING
        elif credit_applied == charge.amount and allocated_payments == 0:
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
    ) - sum(
        (Decimal("0") if charge.skipped else charge.amount for charge in charges),
        Decimal("0"),
    )
    return AccountSettlement(tuple(periods), final_balance)
