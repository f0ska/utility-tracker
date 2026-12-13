"""Shared household plans and provider tariff records."""
import sqlite3
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import db_utility_configuration as configuration
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    HouseholdPlan,
    preset_structure_signature,
)
from core.service_presets import BUILT_IN_PRESETS, built_in_service_type_key
from core.utility_configuration import (
    ServiceTariffPlan,
    TariffMeasurementRole,
    TariffPlan,
)

from .availability import require_available_provider_service
from .records import required_name
from .transactions import HouseholdTransactions


def create_utility_plan(conn, record):
    offering = conn.execute('SELECT provider_id,service_type_id,active FROM utility_provider_offerings WHERE offering_id=?', (record.offering_id,)).fetchone()
    if offering is None or not offering[2]:
        raise HouseholdError('Unknown or inactive provider offering')
    plan = HouseholdPlan(record.plan_id, record.name, 'utility:' + offering[1], record.components, offering[0], record.revision)
    insert_plan(conn, plan, {r.role_key: r.unit for r in record.measurement_roles})
    conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,service_type_id,offering_id,origin,revision) VALUES (?,?,?,?,'explicit',?)", (record.plan_id, offering[0], offering[1], record.offering_id, record.revision))
    conn.executemany('INSERT INTO utility_plan_roles VALUES (?,?,?,?)', [(record.plan_id, r.role_key, r.title, r.unit) for r in record.measurement_roles])


def service_tariff_plan(conn, identity):
    plan = requirement_plan(conn, identity)
    row = conn.execute('SELECT provider_id,catalog_service_id FROM utility_plan_metadata WHERE plan_id=?', (identity,)).fetchone()
    if row is None or row[0] is None or row[1] is None or row[0] != plan.supplier_id:
        raise HouseholdError('Unknown or incompatible provider tariff')
    roles = tuple(TariffMeasurementRole(*r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (identity,)))
    return ServiceTariffPlan(identity, row[0], row[1], plan.name, plan.components, roles, plan.revision)


def utility_plan(conn, identity):
    plan = read_plan(conn, identity)
    row = conn.execute("SELECT p.service_type_id,p.offering_id,o.provider_id,o.service_type_id FROM utility_plan_metadata p JOIN utility_provider_offerings o USING(offering_id) WHERE p.plan_id=?", (identity,)).fetchone()
    if row is None or row[0] != row[3] or plan.supplier_id != row[2] or plan.structure_signature != 'utility:' + row[0]:
        raise HouseholdError('Plan is not an explicit compatible utility tariff')
    roles = tuple(TariffMeasurementRole(*r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (identity,)))
    units = {r[0]: r[1] for r in conn.execute('SELECT component_key,measurement_unit FROM household_plan_components WHERE plan_id=?', (identity,))}
    if any(c.kind is ChargeKind.METERED and units[c.key] != c.unit for c in plan.components):
        raise HouseholdError('Incompatible persisted measurement requirements')
    return TariffPlan(identity, row[1], plan.name, plan.components, roles, plan.revision)


def requirement_plan(conn, identity):
    plan = read_plan(conn, identity)
    requirements = {r[0]: r[1] for r in conn.execute('SELECT component_key,measurement_unit FROM household_plan_components WHERE plan_id=?', (identity,))}
    return replace(plan, components=tuple(replace(c, unit=requirements[c.key]) if c.kind is ChargeKind.METERED else c for c in plan.components))


def read_plan(conn: sqlite3.Connection, plan_id: str) -> HouseholdPlan:
    row = conn.execute('SELECT plan_id,name,structure_signature,supplier_id,revision FROM household_plans WHERE plan_id=?', (plan_id,)).fetchone()
    if row is None:
        raise HouseholdError('Unknown plan')
    components = []
    for key, title, kind, unit, role in conn.execute('SELECT component_key,title,charge_kind,unit,channel_role FROM household_plan_components WHERE plan_id=? ORDER BY component_key', (plan_id,)):
        rates = tuple(TariffRateDefinition(str(d), Decimal(v) if v is not None else None) for d, v in conn.execute('SELECT effective_from,value FROM household_plan_rates WHERE plan_id=? AND component_key=? ORDER BY effective_from', (plan_id, key)))
        components.append(TariffComponentDefinition(key, title, ChargeKind(kind), unit, role, rates))
    return HouseholdPlan(row[0], row[1], row[2], tuple(components), row[3], row[4])


def insert_plan(conn: sqlite3.Connection, plan: HouseholdPlan, measurement_units: dict[str, str]) -> None:
    conn.execute('INSERT INTO household_plans VALUES (?,?,?,?,?)', (plan.plan_id, plan.supplier_id, plan.name, plan.structure_signature, plan.revision))
    for component in plan.components:
        conn.execute('INSERT INTO household_plan_components VALUES (?,?,?,?,?,?,?)', (plan.plan_id, component.key, component.title, component.kind.value, component.unit, component.channel_key, measurement_units.get(component.channel_key or '')))
        for rate in component.rates:
            date.fromisoformat(rate.effective_from)
            if rate.value is not None and (not rate.value.is_finite() or rate.value < 0):
                raise HouseholdError('Invalid tariff rate')
            conn.execute('INSERT INTO household_plan_rates VALUES (?,?,?,?)', (plan.plan_id, component.key, rate.effective_from, str(rate.value) if rate.value is not None else None))


class PlanOperations(HouseholdTransactions):
    def create_utility_plan(self, record: TariffPlan) -> None:
        with self.transaction(write=True) as conn:
            create_utility_plan(conn, record)

    def create_service_tariff_plan(self, record: ServiceTariffPlan) -> None:
        with self.transaction(write=True) as conn:
            require_available_provider_service(conn, record.provider_id, record.catalog_service_id)
            plan = HouseholdPlan(record.plan_id, record.name, 'service', record.components, record.provider_id, record.revision)
            insert_plan(conn, plan, {r.role_key: r.unit for r in record.measurement_roles})
            conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin,revision) VALUES (?,?,?,'explicit',?)", (record.plan_id, record.provider_id, record.catalog_service_id, record.revision))
            conn.executemany('INSERT INTO utility_plan_roles VALUES (?,?,?,?)', [(record.plan_id, r.role_key, r.title, r.unit) for r in record.measurement_roles])

    def list_service_tariff_plans(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ServiceTariffPlan, ...]:
        with self.transaction() as conn:
            result = []
            for (identity,) in conn.execute('SELECT plan_id FROM utility_plan_metadata WHERE provider_id IS NOT NULL AND (? IS NULL OR provider_id=?) AND (? IS NULL OR catalog_service_id=?) ORDER BY plan_id', (provider_id, provider_id, catalog_service_id, catalog_service_id)):
                try:
                    result.append(service_tariff_plan(conn, identity))
                except HouseholdError:
                    continue
            return tuple(result)

    def list_utility_plans(self, offering_id: str | None = None) -> tuple[TariffPlan, ...]:
        with self.transaction() as conn:
            result = []
            for (identity,) in conn.execute('SELECT plan_id FROM utility_plan_metadata WHERE offering_id IS NOT NULL ORDER BY plan_id'):
                try:
                    plan = utility_plan(conn, identity)
                except HouseholdError:
                    continue
                if offering_id is None or plan.offering_id == offering_id:
                    result.append(plan)
            return tuple(result)

    def list_plans(self) -> tuple[HouseholdPlan, ...]:
        with self.transaction() as conn:
            return tuple(read_plan(conn, r[0]) for r in conn.execute('SELECT plan_id FROM household_plans ORDER BY name,plan_id'))

    def get_plan(self, plan_id: str) -> HouseholdPlan:
        with self.transaction() as conn:
            return read_plan(conn, plan_id)

    def create_plan(self, preset_key: str, name: str, supplier_id: str | None = None,
                    rates: dict[str, tuple[TariffRateDefinition, ...]] | None = None) -> HouseholdPlan:
        preset = BUILT_IN_PRESETS.get(preset_key)
        rates = rates or {}
        if set(rates) - {c.key for c in preset.components}:
            raise HouseholdError('Unknown rate component')
        plan = HouseholdPlan(uuid4().hex, required_name(name), preset_structure_signature(preset), tuple(TariffComponentDefinition(c.key, c.title, ChargeKind(c.charge_kind), c.unit, c.channel_key, rates.get(c.key, ())) for c in preset.components), supplier_id)
        with self.transaction(write=True) as conn:
            insert_plan(conn, plan, {c.key: c.unit for c in preset.channels})
            configuration.sync_plan(conn, plan.plan_id, type_id=built_in_service_type_key(preset.key, preset.version))
        return plan

    def copy_plan(self, plan_id: str, name: str, expected_revision: int) -> HouseholdPlan:
        with self.transaction(write=True) as conn:
            old = read_plan(conn, plan_id)
            if old.revision != expected_revision:
                raise HouseholdConflictError('Plan revision changed')
            plan = HouseholdPlan(uuid4().hex, required_name(name), old.structure_signature, old.components, old.supplier_id)
            units = {str(r[0]): str(r[1]) for r in conn.execute('SELECT channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND channel_role IS NOT NULL', (plan_id,))}
            insert_plan(conn, plan, units)
            configuration.sync_plan(conn, plan.plan_id, copy_from=plan_id)
            return plan
