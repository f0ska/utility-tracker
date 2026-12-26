"""Visible names of household payment accounts."""
from collections.abc import Iterable

from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdAccount
from core.settlement import AccountSettlement
from presentation.household_display import distinct_labels


def account_labels(workflows: DesktopWorkflows, accounts: Iterable[HouseholdAccount]) -> dict[str, str]:
    providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
    links = {link.supplier_account_id: link for link in workflows.list_supplier_accounts()}
    captions = []
    for account in accounts:
        link = links.get(account.supplier_account_id or '')
        identity = (f'{account.title} · {providers[link.supplier_id]} · № {link.account_number}'
                    if link else f'{account.title} · Без постачальника')
        captions.append((account.account_id, identity))
    return distinct_labels(captions)


def supplier_account_labels(workflows: DesktopWorkflows) -> dict[str, str]:
    providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
    return distinct_labels([
        (link.supplier_account_id, f'{providers[link.supplier_id]} · № {link.account_number}')
        for link in workflows.list_supplier_accounts()
    ])


def balance_label(settlement: AccountSettlement) -> str:
    balance = settlement.balance
    if balance == 0:
        return 'Баланс 0,00 грн'
    return f'{"Переплата" if balance > 0 else "Борг"} {abs(balance):.2f} грн'
