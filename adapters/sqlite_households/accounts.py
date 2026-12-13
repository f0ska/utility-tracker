"""Shared suppliers and household-owned accounts."""
import sqlite3
from uuid import uuid4

import db_utility_configuration as configuration
from core.households import (
    HouseholdAccount,
    HouseholdConflictError,
    HouseholdError,
)
from core.metering_records import (
    Supplier,
    SupplierAccount,
)

from .records import required_name
from .transactions import HouseholdTransactions


def supplier_for_account(conn: sqlite3.Connection, household_id: str, identity: str) -> str:
    row = conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE household_id=? AND supplier_account_id=?', (household_id, identity)).fetchone()
    if row is None:
        raise HouseholdError('Unknown or foreign supplier account')
    return str(row[0])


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
