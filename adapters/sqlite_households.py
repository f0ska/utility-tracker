"""Transactional household configuration; legacy configuration is never adopted."""
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import db
from adapters.sqlite_metering import SQLiteMetering
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdAccount,
    HouseholdComponentBinding,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdPlan,
    HouseholdService,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
    assert_plan_compatible,
    next_month,
    preset_structure_signature,
    resolve_effective,
    resolve_service,
    validate_month,
)
from core.metering_records import Household, StreamSnapshot, Supplier, SupplierAccount
from core.period_workflow import NamedValue
from core.service_presets import BUILT_IN_PRESETS


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HouseholdError('A nonempty name is required')
    return value.strip()


class SQLiteHouseholds:
    def __init__(self, connection_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = db.get_connection):
        self.connection_factory = connection_factory

    def initialize(self) -> None:
        import db_households
        with self.connection_factory() as conn:
            db_households.initialize(conn)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self.connection_factory() as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            try:
                conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield conn
                conn.commit()
            except sqlite3.IntegrityError as error:
                conn.rollback()
                raise HouseholdError(str(error)) from error
            except Exception:
                conn.rollback()
                raise

    def workspace_context(self) -> HouseholdContext:
        with self.transaction() as conn:
            row = conn.execute('SELECT workspace_kind,household_id FROM household_workspace_state WHERE singleton=1').fetchone()
            return HouseholdContext('legacy', None, 0) if row is None else HouseholdContext(row[0], row[1], 0)

    def save_workspace(self, context: HouseholdContext) -> None:
        if context.workspace_kind not in ('legacy', 'household') or ((context.workspace_kind == 'household') != (context.household_id is not None)):
            raise HouseholdError('Invalid workspace')
        with self.transaction(write=True) as conn:
            if context.household_id is not None and not conn.execute('SELECT 1 FROM metering_households WHERE household_id=?', (context.household_id,)).fetchone():
                raise HouseholdError('Unknown household')
            conn.execute('INSERT INTO household_workspace_state(singleton,workspace_kind,household_id) VALUES (1,?,?) ON CONFLICT(singleton) DO UPDATE SET workspace_kind=excluded.workspace_kind,household_id=excluded.household_id', (context.workspace_kind, context.household_id))

    def list_households(self) -> tuple[Household, ...]:
        with self.transaction() as conn:
            return tuple(Household(*r) for r in conn.execute('SELECT household_id,name,address FROM metering_households ORDER BY name,household_id'))

    def create_household(self, name: str, address: str | None = None) -> Household:
        record = Household(uuid4().hex, _name(name), address)
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_households VALUES (?,?,?)', (record.household_id, record.name, record.address))
        return record

    def list_suppliers(self) -> tuple[Supplier, ...]:
        with self.transaction() as conn:
            return tuple(Supplier(*r) for r in conn.execute('SELECT supplier_id,name FROM metering_suppliers ORDER BY name,supplier_id'))

    def create_supplier(self, name: str) -> Supplier:
        record = Supplier(uuid4().hex, _name(name))
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_suppliers VALUES (?,?)', (record.supplier_id, record.name))
        return record

    def list_supplier_accounts(self, household_id: str) -> tuple[SupplierAccount, ...]:
        with self.transaction() as conn:
            return tuple(SupplierAccount(*r) for r in conn.execute('SELECT supplier_account_id,household_id,supplier_id,account_number FROM metering_supplier_accounts WHERE household_id=? ORDER BY supplier_account_id', (household_id,)))

    def create_supplier_account(self, household_id: str, supplier_id: str, account_number: str) -> SupplierAccount:
        record = SupplierAccount(uuid4().hex, household_id, supplier_id, _name(account_number))
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO metering_supplier_accounts VALUES (?,?,?,?)', (record.supplier_account_id, household_id, supplier_id, record.account_number))
        return record

    def list_accounts(self, household_id: str) -> tuple[HouseholdAccount, ...]:
        """Includes historical and unassigned accounts without moving their balances."""
        with self.transaction() as conn:
            return tuple(HouseholdAccount(*r) for r in conn.execute('SELECT account_id,household_id,title,supplier_account_id,revision FROM household_accounts WHERE household_id=? ORDER BY title,account_id', (household_id,)))

    def create_account(self, household_id: str, title: str, supplier_account_id: str | None = None) -> HouseholdAccount:
        title = _name(title)
        with self.transaction(write=True) as conn:
            if supplier_account_id is not None:
                self._supplier_account(conn, household_id, supplier_account_id)
                row = conn.execute('SELECT account_id,household_id,title,supplier_account_id,revision FROM household_accounts WHERE supplier_account_id=?', (supplier_account_id,)).fetchone()
                if row:
                    return HouseholdAccount(*row)
            record = HouseholdAccount(uuid4().hex, household_id, title, supplier_account_id)
            conn.execute('INSERT INTO household_accounts(account_id,household_id,title,supplier_account_id) VALUES (?,?,?,?)', (record.account_id, household_id, title, supplier_account_id))
            return record

    @staticmethod
    def _supplier_account(conn: sqlite3.Connection, household_id: str, identity: str) -> str:
        row = conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE household_id=? AND supplier_account_id=?', (household_id, identity)).fetchone()
        if row is None:
            raise HouseholdError('Unknown or foreign supplier account')
        return str(row[0])

    @staticmethod
    def _plan(conn: sqlite3.Connection, plan_id: str) -> HouseholdPlan:
        row = conn.execute('SELECT plan_id,name,structure_signature,supplier_id,revision FROM household_plans WHERE plan_id=?', (plan_id,)).fetchone()
        if row is None:
            raise HouseholdError('Unknown plan')
        components = []
        for key, title, kind, unit, role in conn.execute('SELECT component_key,title,charge_kind,unit,channel_role FROM household_plan_components WHERE plan_id=? ORDER BY component_key', (plan_id,)):
            rates = tuple(TariffRateDefinition(str(d), Decimal(v) if v is not None else None) for d, v in conn.execute('SELECT effective_from,value FROM household_plan_rates WHERE plan_id=? AND component_key=? ORDER BY effective_from', (plan_id, key)))
            components.append(TariffComponentDefinition(key, title, ChargeKind(kind), unit, role, rates))
        return HouseholdPlan(row[0], row[1], row[2], tuple(components), row[3], row[4])

    def list_plans(self) -> tuple[HouseholdPlan, ...]:
        with self.transaction() as conn:
            return tuple(self._plan(conn, r[0]) for r in conn.execute('SELECT plan_id FROM household_plans ORDER BY name,plan_id'))

    def get_plan(self, plan_id: str) -> HouseholdPlan:
        with self.transaction() as conn:
            return self._plan(conn, plan_id)

    @staticmethod
    def _insert_plan(conn: sqlite3.Connection, plan: HouseholdPlan, measurement_units: dict[str, str]) -> None:
        conn.execute('INSERT INTO household_plans VALUES (?,?,?,?,?)', (plan.plan_id, plan.supplier_id, plan.name, plan.structure_signature, plan.revision))
        for component in plan.components:
            conn.execute('INSERT INTO household_plan_components VALUES (?,?,?,?,?,?,?)', (plan.plan_id, component.key, component.title, component.kind.value, component.unit, component.channel_key, measurement_units.get(component.channel_key or '')))
            for rate in component.rates:
                date.fromisoformat(rate.effective_from)
                if rate.value is not None and (not rate.value.is_finite() or rate.value < 0):
                    raise HouseholdError('Invalid tariff rate')
                conn.execute('INSERT INTO household_plan_rates VALUES (?,?,?,?)', (plan.plan_id, component.key, rate.effective_from, str(rate.value) if rate.value is not None else None))

    def create_plan(self, preset_key: str, name: str, supplier_id: str | None = None,
                    rates: dict[str, tuple[TariffRateDefinition, ...]] | None = None) -> HouseholdPlan:
        preset = BUILT_IN_PRESETS.get(preset_key)
        rates = rates or {}
        if set(rates) - {c.key for c in preset.components}:
            raise HouseholdError('Unknown rate component')
        plan = HouseholdPlan(uuid4().hex, _name(name), preset_structure_signature(preset), tuple(TariffComponentDefinition(c.key, c.title, ChargeKind(c.charge_kind), c.unit, c.channel_key, rates.get(c.key, ())) for c in preset.components), supplier_id)
        with self.transaction(write=True) as conn:
            self._insert_plan(conn, plan, {c.key: c.unit for c in preset.channels})
        return plan

    def copy_plan(self, plan_id: str, name: str, expected_revision: int) -> HouseholdPlan:
        with self.transaction(write=True) as conn:
            old = self._plan(conn, plan_id)
            if old.revision != expected_revision:
                raise HouseholdConflictError('Plan revision changed')
            plan = HouseholdPlan(uuid4().hex, _name(name), old.structure_signature, old.components, old.supplier_id)
            units = {str(r[0]): str(r[1]) for r in conn.execute('SELECT channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND channel_role IS NOT NULL', (plan_id,))}
            self._insert_plan(conn, plan, units)
            return plan

    @staticmethod
    def _service(conn: sqlite3.Connection, household_id: str, service_id: str) -> HouseholdService:
        row = conn.execute('SELECT service_id,household_id,preset_key,preset_version,title,sort_order,revision FROM household_services WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone()
        if row is None:
            raise HouseholdError('Unknown or foreign service')
        return HouseholdService(*row)

    def list_services(self, household_id: str) -> tuple[HouseholdService, ...]:
        with self.transaction() as conn:
            return tuple(self._service(conn, household_id, r[0]) for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id', (household_id,)))

    @staticmethod
    def _validate_assignment(conn: sqlite3.Connection, service: HouseholdService, account_id: str, plan_id: str, submission: str | None) -> None:
        plan = SQLiteHouseholds._plan(conn, plan_id)
        assert_plan_compatible(BUILT_IN_PRESETS.get(service.preset_key), plan)
        row = conn.execute('SELECT supplier_account_id FROM household_accounts WHERE household_id=? AND account_id=?', (service.household_id, account_id)).fetchone()
        if row is None:
            raise HouseholdError('Unknown or foreign financial account')
        if row[0] is not None:
            supplier = SQLiteHouseholds._supplier_account(conn, service.household_id, row[0])
            if plan.supplier_id is not None and supplier != plan.supplier_id:
                raise HouseholdError('Plan and payment supplier disagree')
        if submission is not None:
            SQLiteHouseholds._supplier_account(conn, service.household_id, submission)

    @staticmethod
    def _bindings(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[HouseholdComponentBinding, ...]:
        return tuple(HouseholdComponentBinding(*r) for r in conn.execute('SELECT household_id,service_id,component_key,stream_id,channel_id FROM household_component_bindings WHERE household_id=? AND service_id=? ORDER BY component_key', (household_id, service_id)))

    @staticmethod
    def _validate_bindings(conn: sqlite3.Connection, service: HouseholdService, bindings: tuple[HouseholdComponentBinding, ...]) -> None:
        preset = BUILT_IN_PRESETS.get(service.preset_key)
        components = {c.key: c for c in preset.components if c.charge_kind == 'metered'}
        channels = {c.key: c for c in preset.channels}
        if len(bindings) != len(components) or {b.component_key for b in bindings} != set(components):
            raise HouseholdError('Exact metered component coverage required')
        role_sources: dict[str, tuple[str, str]] = {}
        for binding in bindings:
            if (binding.household_id, binding.service_id) != (service.household_id, service.service_id):
                raise HouseholdError('Foreign binding')
            component = components[binding.component_key]
            role = component.channel_key or ''
            row = conn.execute('SELECT c.role,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE s.household_id=? AND c.stream_id=? AND c.channel_id=?', (service.household_id, binding.stream_id, binding.channel_id)).fetchone()
            if row is None or tuple(row) != (role, channels[role].unit):
                raise HouseholdError('Incompatible or foreign measurement channel')
            if conn.execute('SELECT 1 FROM metering_activations WHERE stream_id=?', (binding.stream_id,)).fetchone() and not migrated_stream_owned(conn, service.household_id, binding.stream_id):
                raise HouseholdError('Legacy activated stream requires reviewed migration')
            source = (binding.stream_id, binding.channel_id)
            if role in role_sources and role_sources[role] != source:
                raise HouseholdError('One measurement role must use one explicit source')
            role_sources[role] = source

    def create_service(self, household_id: str, preset_key: str, title: str, effective_month: str,
                       account_id: str, plan_id: str, *, submission_supplier_account_id: str | None = None,
                       bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0) -> HouseholdService:
        validate_month(effective_month)
        preset = BUILT_IN_PRESETS.get(preset_key)
        service = HouseholdService(uuid4().hex, household_id, preset_key, preset.version, _name(title), sort_order)
        records = tuple(HouseholdComponentBinding(household_id, service.service_id, *b) for b in bindings)
        with self.transaction(write=True) as conn:
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            self._validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id)
            self._validate_bindings(conn, service, records)
            conn.execute('INSERT INTO household_services VALUES (?,?,?,?,?,?,?)', (service.service_id, household_id, preset_key, preset.version, service.title, sort_order, 0))
            conn.execute('INSERT INTO household_assignments VALUES (?,?,?,?,?,?,0)', (household_id, service.service_id, effective_month, account_id, submission_supplier_account_id, plan_id))
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (household_id, service.service_id, effective_month, 1))
            for b in records:
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (household_id, service.service_id, b.component_key, b.stream_id, b.channel_id))
        return service

    @staticmethod
    def _histories(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
        assignments = tuple(ServiceAssignment(*r) for r in conn.execute('SELECT household_id,service_id,effective_month,account_id,plan_id,submission_supplier_account_id,revision FROM household_assignments WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
        activity = tuple(ServiceActivity(r[0], r[1], r[2], bool(r[3]), r[4]) for r in conn.execute('SELECT household_id,service_id,effective_month,active,revision FROM household_activity WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
        return assignments, activity

    def histories(self, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
        with self.transaction() as conn:
            self._service(conn, household_id, service_id)
            return self._histories(conn, household_id, service_id)

    def resolve_service(self, household_id: str, service_id: str, month: str) -> ResolvedService:
        with self.transaction() as conn:
            service = self._service(conn, household_id, service_id)
            assignments, activity = self._histories(conn, household_id, service_id)
            assignment = resolve_effective(assignments, household_id, service_id, month)
            bindings = self._bindings(conn, household_id, service_id)
            self._validate_assignment(conn, service, assignment.account_id, assignment.plan_id, assignment.submission_supplier_account_id)
            self._validate_bindings(conn, service, bindings)
            return resolve_service(service, month, assignments, activity, self._plan(conn, assignment.plan_id), bindings, BUILT_IN_PRESETS.get(service.preset_key))

    @staticmethod
    def _revision(service: HouseholdService, expected_revision: int) -> None:
        if type(expected_revision) is not int or service.revision != expected_revision:
            raise HouseholdConflictError('Service revision changed')

    @staticmethod
    def _saved_affected(conn: sqlite3.Connection, household_id: str, service_id: str, month: str, next_event: str | None) -> bool:
        return conn.execute('SELECT 1 FROM household_charges WHERE household_id=? AND service_id=? AND month>=? AND (? IS NULL OR month<?) LIMIT 1', (household_id, service_id, month, next_event, next_event)).fetchone() is not None

    def assign_service(self, household_id: str, service_id: str, effective_month: str, account_id: str, plan_id: str,
                       *, expected_revision: int, submission_supplier_account_id: str | None = None) -> HouseholdService:
        validate_month(effective_month)
        with self.transaction(write=True) as conn:
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            self._validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id)
            assignments, _ = self._histories(conn, household_id, service_id)
            current = resolve_effective(assignments, household_id, service_id, effective_month)
            if (current.account_id, current.plan_id, current.submission_supplier_account_id) == (account_id, plan_id, submission_supplier_account_id):
                return service
            following = min((a.effective_month for a in assignments if a.effective_month > effective_month), default=None)
            if self._saved_affected(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Assignment would change a saved charge')
            revision = service.revision + 1
            conn.execute('INSERT INTO household_assignments VALUES (?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,revision=excluded.revision', (household_id, service_id, effective_month, account_id, submission_supplier_account_id, plan_id, revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            return self._service(conn, household_id, service_id)

    def set_activity(self, household_id: str, service_id: str, effective_month: str, active: bool, *, expected_revision: int) -> HouseholdService:
        validate_month(effective_month)
        if type(active) is not bool:
            raise HouseholdError('Activity must be boolean')
        with self.transaction(write=True) as conn:
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            _, history = self._histories(conn, household_id, service_id)
            current = resolve_effective(history, household_id, service_id, effective_month)
            if current.active == active:
                return service
            following = min((a.effective_month for a in history if a.effective_month > effective_month), default=None)
            if self._saved_affected(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Activity would change a saved charge')
            revision = service.revision + 1
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=excluded.active,revision=excluded.revision', (household_id, service_id, effective_month, int(active), revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            if not active:
                final = (date.fromisoformat(effective_month + '-01') - timedelta(days=1)).strftime('%Y-%m')
                for stream_id in sorted({b.stream_id for b in self._bindings(conn, household_id, service_id)}):
                    snapshot = SQLiteMetering._load(conn, stream_id)
                    opened = next((e for e in snapshot.episodes if e.closing is None), None)
                    endpoint = next((r for r in opened.readings if r.month == final), None) if opened else None
                    if endpoint is not None and {v.channel_id for v in endpoint.values} == {c.channel_id for c in snapshot.stream.channels}:
                        close_dormant_stream(conn, household_id, stream_id, final)
            return self._service(conn, household_id, service_id)

    def disconnect_service(self, household_id: str, service_id: str, final_month: str, *, expected_revision: int) -> HouseholdService:
        return self.set_activity(household_id, service_id, next_month(final_month), False, expected_revision=expected_revision)

    def replace_bindings(self, household_id: str, service_id: str, bindings: tuple[HouseholdComponentBinding, ...], *, expected_revision: int) -> HouseholdService:
        with self.transaction(write=True) as conn:
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            self._validate_bindings(conn, service, bindings)
            if set(bindings) == set(self._bindings(conn, household_id, service_id)):
                return service
            if conn.execute('SELECT 1 FROM household_charges WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone():
                raise HouseholdError('Saved measurement bindings are pinned')
            conn.execute('DELETE FROM household_component_bindings WHERE household_id=? AND service_id=?', (household_id, service_id))
            for b in bindings:
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (household_id, service_id, b.component_key, b.stream_id, b.channel_id))
            conn.execute('UPDATE household_services SET revision=revision+1 WHERE household_id=? AND service_id=?', (household_id, service_id))
            return self._service(conn, household_id, service_id)


    @staticmethod
    def _quantity_defaults(conn, household_id, service_id):
        service = SQLiteHouseholds._service(conn, household_id, service_id)
        values = tuple(NamedValue(r[0], Decimal(r[1])) for r in conn.execute('SELECT component_key,value FROM household_quantity_defaults WHERE household_id=? AND service_id=? ORDER BY component_key', (household_id, service_id)))
        return service.revision, values

    def quantity_defaults(self, household_id, service_id):
        with self.transaction() as conn:
            return self._quantity_defaults(conn, household_id, service_id)

    def save_quantity_defaults(self, household_id, service_id, expected_revision, values):
        with self.transaction(write=True) as conn:
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            keys = {c.key for c in BUILT_IN_PRESETS.get(service.preset_key).components if c.charge_kind == 'quantity'}
            if len({v.key for v in values}) != len(values) or {v.key for v in values} != keys:
                raise HouseholdError('Defaults must cover exactly quantity components')
            if any(not isinstance(v.value, Decimal) or not v.value.is_finite() or v.value < 0 for v in values):
                raise HouseholdError('Invalid quantity default')
            conn.execute('DELETE FROM household_quantity_defaults WHERE household_id=? AND service_id=?', (household_id, service_id))
            conn.executemany('INSERT INTO household_quantity_defaults VALUES (?,?,?,?)', [(household_id, service_id, v.key, str(v.value)) for v in values])
            conn.execute('UPDATE household_services SET revision=revision+1 WHERE household_id=? AND service_id=?', (household_id, service_id))

@contextmanager
def charge_write_scope(conn: sqlite3.Connection, purpose: str,
                       identities: tuple[tuple[str, str, str], ...]) -> Iterator[None]:
    """Exact accidental-writer guard; the caller owns transaction/rollback."""
    if not conn.in_transaction:
        raise HouseholdError('Charge scope requires a caller-owned write transaction')
    if purpose not in ('period_save', 'correction') or not isinstance(identities, tuple) or not identities:
        raise HouseholdError('Invalid charge scope')
    if conn.execute('SELECT 1 FROM household_write_scope').fetchone():
        raise HouseholdError('Nested or persisted charge scope')
    if any(not isinstance(identity, tuple) or len(identity) != 3 for identity in identities):
        raise HouseholdError('Invalid charge identity')
    for household, month, service in identities:
        if not isinstance(household, str) or not household.strip() or not isinstance(service, str) or not service.strip():
            raise HouseholdError('Invalid charge identity')
        validate_month(month)
        SQLiteHouseholds._service(conn, household, service)
    if len(set(identities)) != len(identities):
        raise HouseholdError('Duplicate charge identity')
    conn.executemany('INSERT INTO household_write_scope VALUES (?,?,?,?)',
                     [(*identity, purpose) for identity in identities])
    yield
    conn.execute('DELETE FROM household_write_scope')
    if conn.execute('SELECT 1 FROM household_write_scope').fetchone():
        raise HouseholdError('Charge scope cleanup failed')


def stream_collecting(conn: sqlite3.Connection, household_id: str, stream_id: str, month: str) -> bool:
    validate_month(month)
    migrated = conn.execute('SELECT s.cutover_month FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.household_id=? AND s.stream_id=? AND r.completed=1', (household_id, stream_id)).fetchone()
    if migrated and next_month(month) == migrated[0]:
        # The imported continuation owns the boundary preceding new activity.
        return True
    for row in conn.execute('SELECT DISTINCT service_id FROM household_component_bindings WHERE household_id=? AND stream_id=?', (household_id, stream_id)):
        _, history = SQLiteHouseholds._histories(conn, household_id, row[0])
        if history and month >= history[0].effective_month and resolve_effective(history, household_id, row[0], month).active:
            return True
    return False


def close_dormant_stream(conn: sqlite3.Connection, household_id: str, stream_id: str, final_month: str) -> StreamSnapshot:
    """Shared SQL mechanism for lifecycle and period transaction owners."""
    snapshot = SQLiteMetering._load(conn, stream_id)
    if snapshot.stream.household_id != household_id:
        raise HouseholdError('Foreign stream')
    assert_household_stream(conn, household_id, stream_id)
    if stream_collecting(conn, household_id, stream_id, next_month(final_month)):
        return snapshot
    opened = next((e for e in snapshot.episodes if e.closing is None), None)
    if opened is not None:
        reading = next((r for r in opened.readings if r.month == final_month), None)
        if reading is None or {v.channel_id for v in reading.values} != {c.channel_id for c in snapshot.stream.channels}:
            raise HouseholdError('Final active endpoints required before resumption')
        meters = SQLiteMetering()
        snapshot = meters._remove(conn, stream_id, opened.episode_id, final_month, reading.values, snapshot.revision)
    conn.execute('INSERT INTO household_stream_collection(stream_id,household_id,last_active_month,dormant_after_month) VALUES (?,?,?,?) ON CONFLICT(stream_id) DO UPDATE SET last_active_month=excluded.last_active_month,dormant_after_month=excluded.dormant_after_month,revision=revision+1', (stream_id, household_id, final_month, final_month))
    return snapshot


def migrated_stream_owned(conn: sqlite3.Connection, household_id: str, stream_id: str) -> bool:
    return conn.execute('SELECT 1 FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.stream_id=? AND s.household_id=? AND r.completed=1', (stream_id, household_id)).fetchone() is not None


def assert_household_stream(conn: sqlite3.Connection, household_id: str, stream_id: str) -> None:
    if not migrated_stream_owned(conn, household_id, stream_id):
        SQLiteMetering._reject_activated(conn, stream_id)
