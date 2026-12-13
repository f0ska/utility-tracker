"""Month-effective subscription, billing and measurement resolution."""
import sqlite3
from decimal import Decimal
from typing import cast

from core.catalog import (
    ChargeKind,
)
from core.households import (
    HouseholdComponentBinding,
    HouseholdError,
    HouseholdService,
    ResolvedService,
    assert_plan_compatible,
    resolve_effective,
    validate_month,
)
from core.households import (
    resolve_service as resolve_domain_service,
)
from core.period_workflow import (
    NamedValue,
)
from core.service_presets import BUILT_IN_PRESETS
from core.utility_configuration import (
    MeasurementBinding,
    MeterCapability,
)

from .accounts import supplier_for_account
from .plans import read_plan
from .records import read_histories, read_service
from .stream_ownership import assert_household_stream, migrated_stream_owned


def binding_semantics(bindings):
    return tuple(sorted((b.component_key, b.role_key, b.operation, tuple(sorted((s.stream_id, s.channel_id, s.unit) for s in b.sources))) for b in bindings))


def validate_assignment(conn: sqlite3.Connection, service: HouseholdService, account_id: str, plan_id: str, submission: str | None, *, writable: bool = False) -> None:
    plan = read_plan(conn, plan_id)
    if writable and any(c.kind is ChargeKind.QUANTITY for c in plan.components):
        raise HouseholdError('Quantity configuration requires replacement')
    assert_plan_compatible(BUILT_IN_PRESETS.get(cast(str, service.preset_key)), plan)
    row = conn.execute('SELECT supplier_account_id FROM household_accounts WHERE household_id=? AND account_id=?', (service.household_id, account_id)).fetchone()
    if row is None:
        raise HouseholdError('Unknown or foreign financial account')
    if row[0] is not None:
        supplier = supplier_for_account(conn, service.household_id, row[0])
        if plan.supplier_id is not None and supplier != plan.supplier_id:
            raise HouseholdError('Plan and payment supplier disagree')
    if submission is not None:
        supplier_for_account(conn, service.household_id, submission)


def _preset_bindings(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[HouseholdComponentBinding, ...]:
    return tuple(HouseholdComponentBinding(*r) for r in conn.execute('SELECT household_id,service_id,component_key,stream_id,channel_id FROM household_component_bindings WHERE household_id=? AND service_id=? ORDER BY component_key', (household_id, service_id)))


def _uses_measurement_configuration(conn, household_id, service_id, month):
    raw = conn.execute('SELECT billing_method FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (household_id, service_id, month)).fetchone()
    return (raw is not None and raw[0] is not None) or conn.execute("SELECT 1 FROM utility_agreements WHERE household_id=? AND service_id=? AND origin='explicit' UNION ALL SELECT 1 FROM utility_measurement_bindings WHERE household_id=? AND service_id=? AND origin='explicit' AND effective_month<=?", (household_id, service_id, household_id, service_id, month)).fetchone() is not None


def measurement_bindings(conn, household_id, service_id, month):
    """Resolve dated component sources without changing compatibility metadata."""
    validate_month(month)
    service = read_service(conn, household_id, service_id)
    assignments, _ = read_histories(conn, household_id, service_id)
    assignment = resolve_effective(assignments, household_id, service_id, month)
    if assignment.plan_id is None:
        return ()
    plan = read_plan(conn, cast(str, assignment.plan_id))
    if not _uses_measurement_configuration(conn, household_id, service_id, month):
        bindings = _preset_bindings(conn, household_id, service_id)
        validate_bindings(conn, service, bindings)
        components = {c.key: c for c in plan.components}
        return tuple(MeasurementBinding(service_id, b.component_key, components[b.component_key].channel_key or '', assignment.effective_month,
                                       (MeterCapability(b.stream_id, b.channel_id, conn.execute('SELECT unit FROM metering_channels WHERE stream_id=? AND channel_id=?', (b.stream_id, b.channel_id)).fetchone()[0]),)) for b in bindings)
    result = []
    roles = {r[0]: r[1] for r in conn.execute('SELECT role_key,unit FROM utility_plan_roles WHERE plan_id=?', (plan.plan_id,))}
    for component in plan.components:
        if component.kind is not ChargeKind.METERED:
            continue
        row = conn.execute('SELECT effective_month,role_key,operation FROM utility_measurement_bindings WHERE household_id=? AND service_id=? AND component_key=? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (household_id, service_id, component.key, month)).fetchone()
        unit = conn.execute('SELECT measurement_unit FROM household_plan_components WHERE plan_id=? AND component_key=?', (plan.plan_id, component.key)).fetchone()[0]
        if row is None or row[1] != component.channel_key or roles.get(row[1]) != unit or (component.unit and component.unit != unit):
            raise HouseholdError('Missing or incompatible dated measurement binding')
        sources = []
        for stream, channel in conn.execute('SELECT stream_id,channel_id FROM utility_source_terms WHERE service_id=? AND component_key=? AND effective_month=? ORDER BY stream_id,channel_id', (service_id, component.key, row[0])):
            owned = conn.execute('SELECT c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE c.stream_id=? AND c.channel_id=? AND s.household_id=?', (stream, channel, household_id)).fetchone()
            if owned is None or owned[0] != unit:
                raise HouseholdError('Foreign or incompatible measurement source')
            assert_household_stream(conn, household_id, stream)
            sources.append(MeterCapability(stream, channel, owned[0]))
        result.append(MeasurementBinding(service_id, component.key, row[1], row[0], tuple(sources), row[2]))
    return tuple(result)


def validate_bindings(conn: sqlite3.Connection, service: HouseholdService, bindings: tuple[HouseholdComponentBinding, ...]) -> None:
    preset = BUILT_IN_PRESETS.get(cast(str, service.preset_key))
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


def resolve_subscription(conn, household_id, service_id, month):
    """One read-only assembly path for public and caller-owned transactions."""
    validate_month(month)
    service = read_service(conn, household_id, service_id)
    assignments, activity = read_histories(conn, household_id, service_id)
    assignment = resolve_effective(assignments, household_id, service_id, month)
    state = resolve_effective(activity, household_id, service_id, month)
    raw = conn.execute('SELECT billing_method FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month=?', (household_id, service_id, assignment.effective_month)).fetchone()
    if raw is not None and raw[0] is not None:
        plan = read_plan(conn, assignment.plan_id) if assignment.plan_id else None
        if plan is not None:
            ownership = conn.execute('SELECT provider_id,catalog_service_id FROM utility_plan_metadata WHERE plan_id=?', (assignment.plan_id,)).fetchone()
            if ownership is None or tuple(ownership) != (assignment.provider_id, service.catalog_service_id) or plan.supplier_id != assignment.provider_id:
                raise HouseholdError('Provider, service and tariff ownership disagree')
        account = conn.execute('SELECT s.supplier_id FROM household_accounts a JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.household_id=? AND a.account_id=? AND s.household_id=?', (household_id, assignment.account_id, household_id)).fetchone()
        if account is None or account[0] != assignment.provider_id:
            raise HouseholdError('Provider and household account disagree')
        measurement = measurement_bindings(conn, household_id, service_id, month)
        bindings = tuple(HouseholdComponentBinding(household_id, service_id, b.component_key, source.stream_id, source.channel_id) for b in measurement for source in b.sources)
        return ResolvedService(service, assignment, state, plan, bindings, measurement)
    plan = read_plan(conn, cast(str, assignment.plan_id))
    explicit = conn.execute("SELECT 1 FROM utility_agreements WHERE household_id=? AND service_id=? AND origin='explicit'", (household_id, service_id)).fetchone() is not None
    dated = _uses_measurement_configuration(conn, household_id, service_id, month)
    if explicit:
        row = conn.execute("""SELECT c.household_id,c.service_type_id,a.account_id,a.plan_id,a.offering_id,
            p.service_type_id,p.offering_id,o.service_type_id,o.provider_id,
            s.household_id,s.supplier_id
            FROM utility_agreements g JOIN utility_connections c USING(connection_id)
            JOIN utility_assignment_metadata a USING(household_id,service_id)
            JOIN utility_plan_metadata p ON p.plan_id=a.plan_id
            JOIN utility_provider_offerings o ON o.offering_id=a.offering_id
            JOIN utility_service_types t ON t.service_type_id=c.service_type_id
            JOIN household_accounts h ON h.account_id=a.account_id
            JOIN metering_supplier_accounts s ON s.supplier_account_id=h.supplier_account_id
            WHERE g.household_id=? AND g.service_id=? AND a.effective_month=? AND h.household_id=?""", (household_id, service_id, assignment.effective_month, household_id)).fetchone()
        if row is None:
            raise HouseholdError('Missing effective agreement ownership')
        connection_household, type_id, account_id, plan_id, offering_id, plan_type, plan_offering, offering_type, provider_id, account_household, account_provider = row
        if (connection_household != household_id or account_household != household_id
                or {type_id, plan_type, offering_type} != {service.preset_key}
                or (account_id, plan_id) != (assignment.account_id, assignment.plan_id)
                or offering_id != plan_offering or provider_id != plan.supplier_id
                or account_provider != provider_id or plan.structure_signature != 'utility:' + type_id):
            raise HouseholdError('Agreement, type, offering, tariff and account ownership disagree')
        if assignment.submission_supplier_account_id is not None:
            supplier_for_account(conn, household_id, assignment.submission_supplier_account_id)
    else:
        validate_assignment(conn, service, assignment.account_id, cast(str, assignment.plan_id), assignment.submission_supplier_account_id)
        preset = BUILT_IN_PRESETS.get(cast(str, service.preset_key))
        if service.preset_version != preset.version:
            raise HouseholdError('Unsupported preset identity')
    measurement = measurement_bindings(conn, household_id, service_id, month)
    if not dated:
        bindings = _preset_bindings(conn, household_id, service_id)
        return resolve_domain_service(service, month, assignments, activity, plan, bindings, BUILT_IN_PRESETS.get(cast(str, service.preset_key)))
    bindings = tuple(HouseholdComponentBinding(household_id, service_id, b.component_key, source.stream_id, source.channel_id) for b in measurement for source in b.sources)
    return ResolvedService(service, assignment, state, plan, bindings, measurement)


def read_quantity_defaults(conn, household_id, service_id):
    service = read_service(conn, household_id, service_id)
    values = tuple(NamedValue(r[0], Decimal(r[1])) for r in conn.execute('SELECT component_key,value FROM household_quantity_defaults WHERE household_id=? AND service_id=? ORDER BY component_key', (household_id, service_id)))
    return service.revision, values
