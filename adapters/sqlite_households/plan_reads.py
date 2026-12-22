"""Connection-level reads of household tariff plans."""
import sqlite3
from dataclasses import replace
from decimal import Decimal

from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdError, HouseholdPlan


def read_plan(conn: sqlite3.Connection, plan_id: str) -> HouseholdPlan:
    row = conn.execute('SELECT plan_id,name,structure_signature,supplier_id,revision FROM household_plans WHERE plan_id=?', (plan_id,)).fetchone()
    if row is None:
        raise HouseholdError('Unknown plan')
    components = []
    for key, title, kind, unit, role in conn.execute('SELECT component_key,title,charge_kind,unit,channel_role FROM household_plan_components WHERE plan_id=? ORDER BY component_key', (plan_id,)):
        rates = tuple(TariffRateDefinition(str(d), Decimal(v) if v is not None else None) for d, v in conn.execute('SELECT effective_from,value FROM household_plan_rates WHERE plan_id=? AND component_key=? ORDER BY effective_from', (plan_id, key)))
        components.append(TariffComponentDefinition(key, title, ChargeKind(kind), unit, role, rates))
    return HouseholdPlan(row[0], row[1], row[2], tuple(components), row[3], row[4])


def requirement_plan(conn: sqlite3.Connection, plan_id: str) -> HouseholdPlan:
    plan = read_plan(conn, plan_id)
    requirements = dict(conn.execute(
        'SELECT component_key,measurement_unit FROM household_plan_components WHERE plan_id=?',
        (plan_id,),
    ))
    return replace(plan, components=tuple(
        replace(component, unit=requirements[component.key]) if component.kind is ChargeKind.METERED else component
        for component in plan.components
    ))
