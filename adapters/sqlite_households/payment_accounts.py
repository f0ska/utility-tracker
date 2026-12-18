"""Prepare and commit account-only assignment boundaries."""
from dataclasses import replace
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.provider_availability import list_cutoffs
from application.household_storage import AccountReplacementState, NewPaymentAccount
from core.catalog import ChargeKind
from core.households import (
    HouseholdAccount,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdService,
    MeterCapability,
    assert_measurement_compatible,
    assert_service_method_compatible,
    validate_month,
)

from .accounts import linked_supplier_account, read_account, require_selected_household
from .availability import require_available_provider_service
from .plans import service_tariff_plan, utility_plan
from .records import (
    identity_rows,
    read_histories,
    read_service,
    require_household_status,
    required_name,
    retain_displaced_account,
)
from .resolution import resolve_subscription, validate_assignment
from .saved_state import has_saved_charges, saved_months
from .transactions import HouseholdTransactions


def _replacement_state(conn, household, service, month, target):
    from db_household_migration import assert_cutover

    validate_month(month)
    assert_cutover(conn, household, month)
    require_household_status(conn, household, archived=False)
    identity = service.service_id
    if read_service(conn, household, identity) != service:
        raise HouseholdConflictError('Service changed')
    resolved = resolve_subscription(conn, household, identity, month)
    assignment = resolved.assignment
    assignments, activity = read_histories(conn, household, identity)
    following = next((a.effective_month for a in assignments if a.effective_month > month), None)
    old_account = read_account(conn, household, assignment.account_id)
    old_supplier = linked_supplier_account(conn, old_account)
    raw = tuple(conn.execute(
        'SELECT billing_method,provider_id FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month=?',
        (household, identity, assignment.effective_month),
    ).fetchone())
    agreement = conn.execute(
        'SELECT origin,connection_id,revision FROM utility_agreements WHERE household_id=? AND service_id=?',
        (household, identity),
    ).fetchone()
    metadata = conn.execute(
        'SELECT offering_id,origin,account_id,plan_id FROM utility_assignment_metadata WHERE household_id=? AND service_id=? AND effective_month=?',
        (household, identity, assignment.effective_month),
    ).fetchone()
    offering = metadata[0] if metadata else None
    if raw[0] == 'legacy_quantity':
        raise HouseholdError('Quantity configuration requires replacement')

    if isinstance(target, HouseholdAccount):
        if read_account(conn, household, target.account_id) != target:
            raise HouseholdConflictError('Payment account changed')
        if target.account_id == old_account.account_id:
            raise HouseholdError('Choose a different payment account')
        supplier = linked_supplier_account(conn, target)
        provider = supplier.supplier_id if supplier else None
    else:
        required_name(target.title)
        if (target.supplier_id is None) != (target.account_number is None):
            raise HouseholdError('Provide both supplier and account number')
        if target.account_number is not None:
            required_name(target.account_number)
        provider = target.supplier_id
        supplier = None

    providers = identity_rows(conn, 'metering_suppliers', 'supplier_id',
                              {provider, old_supplier.supplier_id if old_supplier else None} - {None})
    if provider is not None and not any(row[0] == provider for row in providers[1]):
        raise HouseholdError('Unknown payment account supplier')
    if has_saved_charges(conn, household, identity, month, following):
        raise HouseholdError('Assignment would change a saved charge')

    validation: tuple[object, ...] = ()
    explicit = agreement is not None and agreement[0] == 'explicit'
    if raw[0] is not None:
        method = assignment.billing_method
        catalog_id = service.catalog_service_id
        if method is None or catalog_id is None or provider is None or provider != assignment.provider_id:
            raise HouseholdError('Provider and household account disagree')
        catalog = require_available_provider_service(conn, provider, catalog_id, month)
        provider_service = conn.execute(
            'SELECT * FROM utility_provider_services WHERE catalog_service_id=? AND provider_id=?',
            (catalog_id, provider),
        ).fetchone()
        plan = service_tariff_plan(conn, assignment.plan_id) if assignment.plan_id else None
        assert_service_method_compatible(method, plan, provider, catalog_id)
        validation = (
            plan, tuple(cutoff for cutoff in list_cutoffs(conn)
                        if cutoff.provider_id == provider and cutoff.catalog_service_id in (None, catalog_id)),
            tuple(catalog), tuple(provider_service),
        )
    elif explicit:
        plan = utility_plan(conn, assignment.plan_id)
        offering_row = conn.execute("""
            SELECT o.*,t.revision FROM utility_provider_offerings o
            JOIN utility_service_types t USING(service_type_id)
            WHERE o.offering_id=? AND o.service_type_id=? AND o.active=1 AND t.archived=0
        """, (offering, service.preset_key)).fetchone()
        if offering_row is None or offering_row['provider_id'] != provider or plan.offering_id != offering:
            raise HouseholdError('Type, offering, tariff and payment account disagree')
        if isinstance(target, HouseholdAccount):
            account_metadata = conn.execute(
                'SELECT household_id,supplier_account_id,provider_id FROM utility_account_metadata WHERE account_id=?',
                (target.account_id,),
            ).fetchone()
            if account_metadata is None or tuple(account_metadata) != (household, target.supplier_account_id, provider):
                raise HouseholdError('Payment account ownership disagrees')
        validation = (plan, tuple(offering_row))
    else:
        plan = resolved.plan
        if plan is None or any(c.kind is ChargeKind.QUANTITY for c in plan.components):
            raise HouseholdError('Quantity or unresolved configuration requires replacement')
        if isinstance(target, HouseholdAccount):
            validate_assignment(conn, service, target.account_id, plan.plan_id,
                                assignment.submission_supplier_account_id, writable=True)
        elif provider is not None and plan.supplier_id not in (None, provider):
            raise HouseholdError('Plan and payment supplier disagree')

    if raw[0] is not None or explicit:
        if next(saved_months(conn, household, month, following), None) is not None:
            raise HouseholdError('Configuration change affects saved month')
        if plan is not None:
            capabilities = tuple(MeterCapability(*row) for row in conn.execute(
                'SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c '
                'JOIN metering_streams s USING(stream_id) WHERE s.household_id=?', (household,),
            ))
            bindings = tuple(replace(binding, effective_month=month)
                             for binding in resolved.measurement_bindings or ())
            assert_measurement_compatible(plan, bindings, capabilities)
    submission = identity_rows(conn, 'metering_supplier_accounts', 'supplier_account_id',
                               {assignment.submission_supplier_account_id} - {None})
    return AccountReplacementState(following, old_account, (
        month, target, resolved, assignments, activity, old_supplier, supplier, raw,
        tuple(agreement) if agreement else None, tuple(metadata) if metadata else None,
        providers, validation, submission,
    ))


def _new_payment_account(conn, household, target):
    link = None
    if target.supplier_id is not None:
        link = uuid4().hex
        conn.execute('INSERT INTO metering_supplier_accounts VALUES (?,?,?,?)',
                     (link, household, target.supplier_id, required_name(target.account_number)))
    account = HouseholdAccount(uuid4().hex, household, required_name(target.title), link)
    conn.execute('INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES (?,?,?,?)',
                 (account.account_id, household, account.title, link))
    configuration.sync_account(conn, account.account_id)
    return account


def _write_replacement(conn, household, service, month, account):
    identity = service.service_id
    revision = service.revision + 1
    effective = conn.execute('''
        SELECT effective_month,submission_supplier_account_id,plan_id,provider_id,billing_method
        FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month<=?
        ORDER BY effective_month DESC LIMIT 1
    ''', (household, identity, month)).fetchone()
    old_month, submission, plan, provider, method = effective
    metadata = conn.execute(
        'SELECT offering_id FROM utility_assignment_metadata WHERE household_id=? AND service_id=? AND effective_month=?',
        (household, identity, old_month),
    ).fetchone()
    retain_displaced_account(conn, household, identity, month, account.account_id)
    conn.execute('''
        INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,
            submission_supplier_account_id,plan_id,provider_id,billing_method,revision)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET
            account_id=excluded.account_id, revision=excluded.revision
    ''', (household, identity, month, account.account_id, submission, plan, provider, method, revision))
    conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?',
                 (revision, household, identity))
    explicit = conn.execute(
        "SELECT 1 FROM utility_agreements WHERE household_id=? AND service_id=? AND origin='explicit'",
        (household, identity),
    ).fetchone()
    if method is not None or explicit:
        conn.execute('UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=?',
                     (revision, household, identity))
        configuration.write_assignment_boundary(conn, household, identity, month,
                                                metadata[0] if metadata else None, account.account_id, plan)
    else:
        configuration.sync_legacy_assignment_boundary(conn, household, identity, month, account.account_id, plan)
    return read_service(conn, household, identity)


class PaymentAccountOperations(HouseholdTransactions):
    def prepare_account_replacement(
        self, household_id: str, service: HouseholdService, month: str, target: HouseholdAccount | NewPaymentAccount,
    ) -> AccountReplacementState:
        with self.transaction() as conn:
            return _replacement_state(conn, household_id, service, month, target)

    def replace_payment_account(
        self, context: HouseholdContext, service: HouseholdService, month: str,
        target: HouseholdAccount | NewPaymentAccount, expected: AccountReplacementState,
    ) -> HouseholdService:
        with self.transaction(write=True) as conn:
            household = require_selected_household(conn, context)
            try:
                current = _replacement_state(conn, household, service, month, target)
            except HouseholdError as error:
                raise HouseholdConflictError('Payment account replacement changed') from error
            if current != expected:
                raise HouseholdConflictError('Payment account replacement changed')
            account = _new_payment_account(conn, household, target) if isinstance(target, NewPaymentAccount) else target
            return _write_replacement(conn, household, service, month, account)
