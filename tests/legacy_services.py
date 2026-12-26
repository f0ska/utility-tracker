"""Services in the forms that older databases hold and no desktop creates any more.

Storage still reads, validates and bills them, so tests write them directly.
"""
from dataclasses import dataclass
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.plans import insert_plan
from adapters.sqlite_households.records import read_service
from application.household_storage import ServiceSetup
from core.catalog import ChargeKind
from core.households import (
    HouseholdPlan,
    HouseholdService,
    MeasurementBinding,
)
from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan
from core.service_presets import BUILT_IN_PRESETS


@dataclass(frozen=True)
class OfferedService:
    """A service of a service type, bought from a provider through an offering."""
    household_id: str
    service_type_id: str
    offering_id: str
    plan_id: str
    account_id: str
    effective_month: str
    title: str
    bindings: tuple[MeasurementBinding, ...] = ()


def create_service_type(store: SQLiteHouseholds, record: ServiceType) -> None:
    with store.transaction(write=True) as conn:
        conn.execute('INSERT INTO utility_service_types VALUES (?,?,?,?,?)', (
            record.service_type_id, record.title, record.measurement_kind, record.revision, record.archived))


def create_provider_offering(store: SQLiteHouseholds, record: ProviderOffering) -> None:
    with store.transaction(write=True) as conn:
        conn.execute('INSERT INTO utility_provider_offerings VALUES (?,?,?,?,?)', (
            record.offering_id, record.provider_id, record.service_type_id, record.revision, record.active))


def create_offered_plan(store: SQLiteHouseholds, record: TariffPlan) -> None:
    with store.transaction(write=True) as conn:
        provider, service_type = conn.execute(
            'SELECT provider_id,service_type_id FROM utility_provider_offerings WHERE offering_id=?',
            (record.offering_id,)).fetchone()
        plan = HouseholdPlan(record.plan_id, record.name, 'utility:' + service_type, record.components, provider, record.revision)
        insert_plan(conn, plan, {role.role_key: role.unit for role in record.measurement_roles})
        conn.execute(
            "INSERT INTO utility_plan_metadata(plan_id,provider_id,service_type_id,offering_id,origin,revision) VALUES (?,?,?,?,'explicit',?)",
            (record.plan_id, provider, service_type, record.offering_id, record.revision))
        conn.executemany('INSERT INTO utility_plan_roles VALUES (?,?,?,?)', [
            (record.plan_id, role.role_key, role.title, role.unit) for role in record.measurement_roles])


def _insert_service(conn, household_id: str, preset_key: str, version: int, title: str, sort_order: int,
                    month: str, account_id: str, submission_account_id: str | None, plan_id: str) -> str:
    identity = uuid4().hex
    conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title,sort_order,revision) VALUES (?,?,?,?,?,?,0)',
                 (identity, household_id, preset_key, version, title, sort_order))
    conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,?,?,0)',
                 (household_id, identity, month, account_id, submission_account_id, plan_id))
    conn.execute('INSERT INTO household_activity VALUES (?,?,?,1,0)', (household_id, identity, month))
    return identity


def create_preset_service(
    store: SQLiteHouseholds, household_id: str, preset_key: str, title: str, effective_month: str, account_id: str,
    plan_id: str, *, submission_supplier_account_id: str | None = None,
    bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0,
) -> HouseholdService:
    """Add a service of a built-in preset, measured through component bindings."""
    preset = BUILT_IN_PRESETS.get(preset_key)
    with store.transaction(write=True) as conn:
        identity = _insert_service(conn, household_id, preset_key, preset.version, title, sort_order, effective_month,
                                   account_id, submission_supplier_account_id, plan_id)
        conn.executemany('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', [
            (household_id, identity, *binding) for binding in bindings])
        configuration.sync_service(conn, household_id, identity)
        return read_service(conn, household_id, identity)


def create_offered_service(store: SQLiteHouseholds, setup: OfferedService) -> HouseholdService:
    """Add a service of an explicit service type with dated measurement bindings.

    A plan that names a catalogue service is connected through the operation the desktops use.
    """
    household, month = setup.household_id, setup.effective_month
    with store.transaction() as conn:
        provider, catalog_service = conn.execute(
            'SELECT provider_id,catalog_service_id FROM utility_plan_metadata WHERE plan_id=?', (setup.plan_id,)).fetchone()
    if catalog_service is not None:
        metered = any(component.kind is ChargeKind.METERED for component in store.get_plan(setup.plan_id).components)
        return store.commit_service(store.prepare_service(ServiceSetup(
            household, provider, setup.account_id, 'metered' if metered else 'fixed', month, catalog_service,
            setup.title, setup.plan_id, bindings=setup.bindings)))
    with store.transaction(write=True) as conn:
        conn.execute('INSERT OR IGNORE INTO utility_connections VALUES (?,?,?)', (uuid4().hex, household, setup.service_type_id))
        connection, = conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?',
                                   (household, setup.service_type_id)).fetchone()
        identity = _insert_service(conn, household, setup.service_type_id, 1, setup.title, 0, month, setup.account_id, None, setup.plan_id)
        conn.execute("INSERT INTO utility_agreements VALUES (?,?,?,'explicit',0)", (identity, household, connection))
        conn.execute("INSERT INTO utility_assignment_metadata VALUES (?,?,?,?,?,?,'explicit')",
                     (household, identity, month, setup.offering_id, setup.account_id, setup.plan_id))
        conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,1,'explicit')", (household, identity, month))
        configuration.sync_account(conn, setup.account_id)
        for binding in setup.bindings:
            conn.execute("INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,?,'explicit')",
                         (household, identity, binding.component_key, month, binding.role_key, binding.operation))
            for source in binding.sources:
                if not conn.execute('SELECT 1 FROM utility_meter_metadata WHERE stream_id=?', (source.stream_id,)).fetchone():
                    configuration.sync_stream(conn, source.stream_id)
                conn.execute('UPDATE utility_meter_metadata SET service_type_id=? WHERE stream_id=? AND service_type_id IS NULL',
                             (setup.service_type_id, source.stream_id))
                conn.execute('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)',
                             (identity, binding.component_key, month, source.stream_id, source.channel_id))
        return read_service(conn, household, identity)
