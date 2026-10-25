"""Append-only household money and frozen-account settlement."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from core.account_ledger import HouseholdLedgerFact
from core.households import HouseholdError, validate_month
from core.period_workflow import BilledUpdate
from core.settlement import (
    AccountAdjustment,
    AccountCharge,
    AccountPayment,
    settle_account,
)


class HouseholdLedger:
    def __init__(self, households, household_id: str):
        self.households = households
        self.household_id = household_id

    def _account(self, conn, account_id):
        if not conn.execute('SELECT 1 FROM household_accounts WHERE household_id=? AND account_id=?', (self.household_id, account_id)).fetchone():
            raise HouseholdError('Unknown or foreign account')

    def _charge(self, conn, month, service_id):
        validate_month(month)
        row = conn.execute('SELECT * FROM household_charges WHERE household_id=? AND month=? AND service_id=?', (self.household_id, month, service_id)).fetchone()
        if row is None:
            raise HouseholdError('Unknown or foreign charge')
        return row

    @staticmethod
    def _amount(amount, *, adjustment=False):
        if not isinstance(amount, Decimal) or not amount.is_finite() or (amount == 0 if adjustment else amount < 0):
            raise HouseholdError('Invalid financial amount')
        return str(amount)

    @staticmethod
    def _reason(reason):
        if not isinstance(reason, str) or not reason.strip():
            raise HouseholdError('A reason is required')
        return reason.strip()

    def _skipped(self, conn, month, service):
        return conn.execute('SELECT s.fact_id FROM household_skips s LEFT JOIN household_skip_reversals r USING(fact_id) WHERE s.household_id=? AND s.month=? AND s.service_id=? AND r.fact_id IS NULL', (self.household_id, month, service)).fetchone()

    def append_account_payment(self, account_id, month, amount, paid_date):
        return self._payment(account_id, month, amount, paid_date)

    def _payment(self, account_id, month, amount, paid_date, service_id=None):
        validate_month(month)
        value = self._amount(amount)
        try:
            if date.fromisoformat(paid_date).isoformat() != paid_date:
                raise ValueError
        except (ValueError, TypeError) as error:
            raise HouseholdError('Invalid payment date') from error
        fact_id = uuid4().hex
        with self.households.transaction(write=True) as conn:
            if service_id is not None:
                account_id = self._charge(conn, month, service_id)['account_id']
                if self._skipped(conn, month, service_id):
                    raise HouseholdError('Charge is skipped')
            self._account(conn, account_id)
            conn.execute('INSERT INTO household_payments(fact_id,household_id,account_id,effective_month,amount,paid_date,source_month,source_service_id) VALUES (?,?,?,?,?,?,?,?)', (fact_id, self.household_id, account_id, month, value, paid_date, month if service_id else None, service_id))
        return fact_id

    def append_payment(self, month, service_id, amount, paid_date):
        return self._payment(None, month, amount, paid_date, service_id)

    def update_billed(self, month, service_id, amount):
        BilledUpdate(service_id, amount).validate()
        with self.households.transaction(write=True) as conn:
            self._charge(conn, month, service_id)
            conn.execute('UPDATE household_charges SET billed=?,revision=revision+1 WHERE household_id=? AND month=? AND service_id=?', (None if amount is None else str(amount), self.household_id, month, service_id))

    def append_skip(self, month, service_id):
        fact_id = uuid4().hex
        with self.households.transaction(write=True) as conn:
            self._charge(conn, month, service_id)
            if self._skipped(conn, month, service_id) or conn.execute('SELECT 1 FROM household_payments p LEFT JOIN household_payment_reversals r USING(fact_id) WHERE p.household_id=? AND p.source_month=? AND p.source_service_id=? AND r.fact_id IS NULL', (self.household_id, month, service_id)).fetchone():
                raise HouseholdError('Charge is already paid or skipped')
            conn.execute('INSERT INTO household_skips(fact_id,household_id,month,service_id) VALUES (?,?,?,?)', (fact_id, self.household_id, month, service_id))
        return fact_id

    def reverse_skip(self, month, service_id, reason):
        reason = self._reason(reason)
        with self.households.transaction(write=True) as conn:
            self._charge(conn, month, service_id)
            fact = self._skipped(conn, month, service_id)
            if fact is None:
                raise HouseholdError('Active skip not found')
            conn.execute('INSERT INTO household_skip_reversals(fact_id,household_id,reason) VALUES (?,?,?)', (fact[0], self.household_id, reason))

    def append_adjustment(self, account_id, month, amount, reason):
        validate_month(month)
        value, reason = self._amount(amount, adjustment=True), self._reason(reason)
        fact_id = uuid4().hex
        with self.households.transaction(write=True) as conn:
            self._account(conn, account_id)
            conn.execute('INSERT INTO household_adjustments(fact_id,household_id,account_id,effective_month,amount,reason) VALUES (?,?,?,?,?,?)', (fact_id, self.household_id, account_id, month, value, reason))
        return fact_id

    def _reverse(self, kind, account_id, fact_id, reason):
        reason = self._reason(reason)
        with self.households.transaction(write=True) as conn:
            self._account(conn, account_id)
            cursor = conn.execute(f'INSERT INTO household_{kind}_reversals(fact_id,household_id,account_id,reason) SELECT fact_id,household_id,account_id,? FROM household_{kind}s f WHERE household_id=? AND account_id=? AND fact_id=? AND NOT EXISTS(SELECT 1 FROM household_{kind}_reversals r WHERE r.fact_id=f.fact_id)', (reason, self.household_id, account_id, fact_id))
            if cursor.rowcount != 1:
                raise HouseholdError('Active fact not found in account')

    def reverse_payment(self, account_id, fact_id, reason):
        self._reverse('payment', account_id, fact_id, reason)

    def reverse_adjustment(self, account_id, fact_id, reason):
        self._reverse('adjustment', account_id, fact_id, reason)

    def _facts(self, conn, kind, account_id):
        self._account(conn, account_id)
        return tuple(conn.execute(f'SELECT f.* FROM household_{kind}s f LEFT JOIN household_{kind}_reversals r USING(fact_id) WHERE f.household_id=? AND f.account_id=? AND r.fact_id IS NULL ORDER BY f.effective_month,f.created_at,f.fact_id', (self.household_id, account_id)))

    def list_payments(self, account_id):
        with self.households.transaction() as conn:
            return tuple(HouseholdLedgerFact(r['fact_id'], r['effective_month'], Decimal(r['amount']), r['paid_date'], r['source_month'], r['source_service_id']) for r in self._facts(conn, 'payment', account_id))

    def list_adjustments(self, account_id):
        with self.households.transaction() as conn:
            return tuple(HouseholdLedgerFact(r['fact_id'], r['effective_month'], Decimal(r['amount']), reason=r['reason']) for r in self._facts(conn, 'adjustment', account_id))

    def _read(self, conn, account_id):
        self._account(conn, account_id)
        grouped = {}
        for row in conn.execute('SELECT * FROM household_charges WHERE household_id=? AND account_id=? ORDER BY month,service_id', (self.household_id, account_id)):
            amount, skipped, alternatives = grouped.get(row['month'], (Decimal(0), True, {Decimal(0)}))
            if not self._skipped(conn, row['month'], row['service_id']):
                calculated = row['calculated']
                imported = conn.execute('SELECT calculated_eligible FROM household_migration_charge_facts WHERE household_id=? AND month=? AND service_id=?', (self.household_id, row['month'], row['service_id'])).fetchone()
                if imported is not None and not imported[0] and calculated is not None and Decimal(calculated) == 0:
                    calculated = None
                preferred = calculated if row['obligation_basis'] == 'calculated' else row['billed']
                alternate = row['billed'] if row['obligation_basis'] == 'calculated' else calculated
                amount += Decimal(preferred if preferred is not None else alternate or '0')
                alternatives = {a + b for a in alternatives for b in ({Decimal(v) for v in (preferred, alternate) if v is not None} or {Decimal(0)})}
                skipped = False
            grouped[row['month']] = amount, skipped, alternatives
        charges = tuple(AccountCharge(month, amount, skipped, tuple(sorted(alternatives - {amount}))) for month, (amount, skipped, alternatives) in grouped.items())
        payments = tuple(AccountPayment(r['effective_month'], Decimal(r['amount'])) for r in self._facts(conn, 'payment', account_id))
        adjustments = tuple(AccountAdjustment(r['effective_month'], Decimal(r['amount'])) for r in self._facts(conn, 'adjustment', account_id))
        return settle_account(charges, payments, adjustments)

    def get(self, account_id):
        with self.households.transaction() as conn:
            return self._read(conn, account_id)

    def accounts(self):
        with self.households.transaction() as conn:
            return tuple((r['account_id'], self._read(conn, r['account_id'])) for r in conn.execute('SELECT account_id FROM household_accounts WHERE household_id=? ORDER BY account_id', (self.household_id,)))

    def financial_form_state(self, month, *, account_id=None, service_id=None):
        validate_month(month)
        with self.households.transaction() as conn:
            if service_id is not None:
                charge = self._charge(conn, month, service_id)
                return charge['account_id'], charge['revision']
            self._account(conn, account_id)
            row = conn.execute('SELECT revision FROM household_accounts WHERE household_id=? AND account_id=?', (self.household_id, account_id)).fetchone()
            return account_id, row[0]

    def submit(self, command):
        """Validate retained state and execute one command in the same transaction."""
        from core.households import HouseholdConflictError

        form = command.form
        if form.context.household_id != self.household_id:
            raise HouseholdError('Foreign financial command')
        # The command transaction owns all checks and writes. Public low-level
        # commands are reused with a savepoint-free transaction view below.
        with self.households.transaction(write=True) as conn:
            if form.service_id is not None:
                row = self._charge(conn, form.month, form.service_id)
            else:
                self._account(conn, form.account_id)
                row = conn.execute('SELECT * FROM household_accounts WHERE household_id=? AND account_id=?', (self.household_id, form.account_id)).fetchone()
            if row['revision'] != form.expected_revision or row['account_id'] != form.account_id:
                raise HouseholdConflictError('Financial form changed')
            local = HouseholdLedger(_TransactionView(conn), self.household_id)
            action = command.action
            if action == 'payment':
                if form.service_id is None:
                    return local.append_account_payment(form.account_id, form.month, command.amount, command.paid_date)
                return local.append_payment(form.month, form.service_id, command.amount, command.paid_date)
            if action == 'adjustment':
                return local.append_adjustment(form.account_id, form.month, command.amount, command.reason)
            if action == 'reverse_payment' and form.service_id is not None:
                if not conn.execute('SELECT 1 FROM household_payments WHERE household_id=? AND account_id=? AND fact_id=? AND source_month=? AND source_service_id=?', (self.household_id, form.account_id, command.fact_id, form.month, form.service_id)).fetchone():
                    raise HouseholdError('Payment does not belong to this charge')
            if action in ('reverse_payment', 'reverse_adjustment'):
                return getattr(local, action)(form.account_id, command.fact_id, command.reason)
            if form.service_id is None:
                raise HouseholdError('Charge action requires a saved charge')
            if action == 'skip':
                return local.append_skip(form.month, form.service_id)
            if action == 'cancel_skip':
                return local.reverse_skip(form.month, form.service_id, command.reason)
            if action == 'billed':
                return local.update_billed(form.month, form.service_id, command.amount)
            raise HouseholdError('Unknown financial action')


    def has_outstanding_before(self, month):
        from core.settlement import SettlementStatus
        return any(p.period < month and p.status is SettlementStatus.OUTSTANDING for _, account in self.accounts() for p in account.periods)


class _TransactionView:
    """Reuse append logic under the existing owner; never commit independently."""
    def __init__(self, conn):
        self.conn = conn

    def transaction(self, *, write=False):
        from contextlib import nullcontext
        return nullcontext(self.conn)
