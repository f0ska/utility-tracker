"""Shared suppliers and household-owned accounts."""
import sqlite3
from dataclasses import replace
from typing import Literal
from uuid import uuid4

import db_utility_configuration as configuration
from application.household_storage import AccountCorrectionState, AccountServiceUse
from core.households import (
    HouseholdAccount,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
)
from core.metering_records import (
    Supplier,
    SupplierAccount,
)

from .records import (
    read_histories,
    read_service,
    require_household_status,
    required_name,
    retired_provider_interval,
)
from .transactions import HouseholdTransactions


def supplier_for_account(conn: sqlite3.Connection, household_id: str, identity: str) -> str:
    row = conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE household_id=? AND supplier_account_id=?', (household_id, identity)).fetchone()
    if row is None:
        raise HouseholdError('Unknown or foreign supplier account')
    return str(row[0])


def read_account(conn, household_id, account_id):
    row = conn.execute(
        'SELECT account_id,household_id,title,supplier_account_id,revision '
        'FROM household_accounts WHERE household_id=? AND account_id=?',
        (household_id, account_id),
    ).fetchone()
    if row is None:
        raise HouseholdError('Unknown or foreign payment account')
    return HouseholdAccount(*row)


def linked_supplier_account(conn, account):
    if account.supplier_account_id is None:
        return None
    return SupplierAccount(*conn.execute(
        'SELECT supplier_account_id,household_id,supplier_id,account_number '
        'FROM metering_supplier_accounts WHERE household_id=? AND supplier_account_id=?',
        (account.household_id, account.supplier_account_id),
    ).fetchone())


def require_selected_household(conn, context):
    household = context.household_id
    if household is None or context.workspace_kind != 'household':
        raise HouseholdConflictError('Workspace changed')
    require_household_status(conn, household, archived=False)
    row = conn.execute(
        "SELECT household_id FROM household_workspace_state WHERE singleton=1 AND workspace_kind='household'"
    ).fetchone()
    if row is None or row[0] != household:
        raise HouseholdConflictError('Workspace changed')
    return household


def correction_state(conn, household_id, account_id, month):
    account = read_account(conn, household_id, account_id)
    supplier = linked_supplier_account(conn, account)
    interests = (account_id, account.supplier_account_id)
    uses = set()
    active_services = set()
    for row in conn.execute('SELECT service_id FROM household_services WHERE household_id=?', (household_id,)):
        service_id = row[0]
        service = read_service(conn, household_id, service_id)
        assignments, activity = read_histories(conn, household_id, service_id)
        effective_activity = max(
            (event for event in activity if event.effective_month <= month),
            key=lambda event: event.effective_month, default=None,
        )
        if (effective_activity is not None and effective_activity.active
                and not retired_provider_interval(conn, household_id, service_id, month)):
            active_services.add(service_id)
        current = max((a.effective_month for a in assignments if a.effective_month <= month), default=None)
        for a in assignments:
            status: Literal["current", "previous", "scheduled"]
            if a.effective_month == current:
                status = "current"
            elif a.effective_month > month:
                status = "scheduled"
            else:
                status = "previous"
            if a.account_id == account_id:
                uses.add(AccountServiceUse(service, "payment", status))
            if supplier is not None and a.submission_supplier_account_id == supplier.supplier_account_id:
                uses.add(AccountServiceUse(service, "submission", status))
        charge_rows = tuple(conn.execute(
            'SELECT account_id, submission_supplier_account_id FROM household_charges WHERE household_id=? AND service_id=?',
            (household_id, service_id),
        ))
        if any(row[0] == interests[0] for row in charge_rows) or conn.execute(
            'SELECT 1 FROM household_displaced_accounts WHERE household_id=? AND service_id=? AND account_id=?',
            (household_id, service_id, account_id),
        ).fetchone():
            uses.add(AccountServiceUse(service, "payment", "previous"))
        if supplier is not None and any(row[1] == interests[1] for row in charge_rows):
            uses.add(AccountServiceUse(service, "submission", "previous"))
    ordered_uses = tuple(sorted(
        uses, key=lambda use: (use.service.sort_order, use.service.service_id, use.role, use.status),
    ))
    active_uses = tuple(use for use in ordered_uses
                        if use.status == "current" and use.service.service_id in active_services)
    return AccountCorrectionState(account, supplier, ordered_uses, active_uses)


class AccountOperations(HouseholdTransactions):
    def list_suppliers(self) -> tuple[Supplier, ...]:
        with self.transaction() as conn:
            return tuple(Supplier(*r) for r in conn.execute('SELECT supplier_id,name FROM metering_suppliers ORDER BY name,supplier_id'))

    def create_supplier(self, name: str) -> Supplier:
        record = Supplier(uuid4().hex, required_name(name))
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_suppliers VALUES (?,?)', (record.supplier_id, record.name))
        return record

    def rename_supplier(self, supplier_id: str, expected_name: str, name: str) -> Supplier:
        record = Supplier(supplier_id, required_name(name))
        with self.transaction(write=True) as conn:
            result = conn.execute(
                'UPDATE metering_suppliers SET name=? WHERE supplier_id=? AND name=?',
                (record.name, supplier_id, expected_name),
            )
            if result.rowcount != 1:
                raise HouseholdConflictError('Provider is missing or its name has changed')
        return record

    def list_supplier_accounts(self, household_id: str) -> tuple[SupplierAccount, ...]:
        with self.transaction() as conn:
            return tuple(SupplierAccount(*r) for r in conn.execute('SELECT supplier_account_id,household_id,supplier_id,account_number FROM metering_supplier_accounts WHERE household_id=? ORDER BY supplier_account_id', (household_id,)))

    def create_supplier_account(self, household_id: str, supplier_id: str, account_number: str) -> SupplierAccount:
        record = SupplierAccount(uuid4().hex, household_id, supplier_id, required_name(account_number))
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_supplier_accounts VALUES (?,?,?,?)', (record.supplier_account_id, household_id, supplier_id, record.account_number))
        return record

    def list_accounts(self, household_id: str) -> tuple[HouseholdAccount, ...]:
        """Includes historical and unassigned accounts without moving their balances."""
        with self.transaction() as conn:
            return tuple(HouseholdAccount(*r) for r in conn.execute('SELECT account_id,household_id,title,supplier_account_id,revision FROM household_accounts WHERE household_id=? ORDER BY title,account_id', (household_id,)))

    def create_account(self, household_id: str, title: str, supplier_account_id: str | None = None) -> HouseholdAccount:
        title = required_name(title)
        with self.transaction(write=True) as conn:
            if supplier_account_id is not None:
                supplier_for_account(conn, household_id, supplier_account_id)
                row = conn.execute('SELECT account_id,household_id,title,supplier_account_id,revision FROM household_accounts WHERE supplier_account_id=?', (supplier_account_id,)).fetchone()
                if row:
                    return HouseholdAccount(*row)
            record = HouseholdAccount(uuid4().hex, household_id, title, supplier_account_id)
            conn.execute('INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES (?,?,?,?)', (record.account_id, household_id, title, supplier_account_id))
            configuration.sync_account(conn, record.account_id)
            return record


    def displaced_account_ids(self, household_id: str, service_id: str) -> tuple[str, ...]:
        with self.transaction() as conn:
            read_service(conn, household_id, service_id)
            return tuple(row[0] for row in conn.execute(
                'SELECT account_id FROM household_displaced_accounts WHERE household_id=? AND service_id=? ORDER BY account_id',
                (household_id, service_id),
            ))

    def account_correction_state(self, household_id: str, account_id: str, month: str) -> AccountCorrectionState:
        with self.transaction() as conn:
            require_household_status(conn, household_id, archived=False)
            return correction_state(conn, household_id, account_id, month)

    def correct_account(self, context: HouseholdContext, expected: AccountCorrectionState, month: str,
                        title: str, account_number: str | None) -> HouseholdAccount:
        with self.transaction(write=True) as conn:
            household = require_selected_household(conn, context)
            current = correction_state(conn, household, expected.account.account_id, month)
            if current != expected:
                raise HouseholdConflictError('Account correction impact changed')
            account, supplier = current.account, current.supplier_account
            title = required_name(title)
            if supplier is None:
                if account_number is not None:
                    raise HouseholdError('Internal account has no supplier account number')
            elif account_number is None:
                raise HouseholdError('Supplier account number required')
            else:
                account_number = required_name(account_number)
            if title == account.title and (supplier is None or account_number == supplier.account_number):
                return account
            if supplier is not None and account_number != supplier.account_number:
                conn.execute('UPDATE metering_supplier_accounts SET account_number=? WHERE household_id=? AND supplier_account_id=?',
                             (account_number, household, supplier.supplier_account_id))
            result = replace(account, title=title, revision=account.revision + 1)
            conn.execute('UPDATE household_accounts SET title=?,revision=? WHERE household_id=? AND account_id=?',
                         (result.title, result.revision, household, result.account_id))
            return result
