"""Household service creation, subscription configuration and lifecycle."""
from datetime import date
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.provider_availability import (
    require_assignment_open,
)
from application.household_storage import (
    HouseholdMeterServiceConfiguration,
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
)
from core.households import (
    HouseholdComponentBinding,
    HouseholdError,
    HouseholdService,
    ResolvedService,
    ServiceActivity,
    ServiceAssignment,
    next_month,
    resolve_effective,
    validate_month,
)
from core.service_catalogue import ServiceType
from core.service_presets import BUILT_IN_PRESETS

from .collection import (
    assert_outstanding_service_intervals,
    finish_collection_change,
    outstanding_service_intervals,
    subscription_collection_before,
)
from .records import (
    read_histories,
    read_service,
    require_household_status,
    require_revision,
    required_name,
    retain_displaced_account,
    retired_provider_interval,
)
from .reporting_month import earliest_desktop_month
from .resolution import (
    _preset_bindings,
    read_quantity_defaults,
    reject_removed_meter_sources,
    resolve_subscription,
    validate_assignment,
    validate_bindings,
)
from .saved_state import (
    assert_reactivation_preserves_saved_periods,
    has_saved_charges,
    saved_months,
)
from .subscription_configuration import commit_subscription, prepare_subscription
from .transactions import HouseholdTransactions


def write_activity_boundary(conn, service: HouseholdService, effective_month: str, active: bool) -> None:
    household_id, service_id = service.household_id, service.service_id
    revision = service.revision + 1
    conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=excluded.active,revision=excluded.revision', (household_id, service_id, effective_month, int(active), revision))
    conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
    configuration.sync_service(conn, household_id, service_id, mutation='activity', effective_month=effective_month)


class SubscriptionOperations(HouseholdTransactions):
    def prepare_service(self, command: ServiceSetup | ServiceChange):
        with self.transaction() as conn:
            return prepare_subscription(conn, command)

    def commit_service(self, expected: ServiceConfigurationPreparation):
        with self.transaction(write=True) as conn:
            return commit_subscription(conn, expected, check_gains=True, desktop_clock=self._desktop_clock)

    def list_services(self, household_id: str) -> tuple[HouseholdService, ...]:
        with self.transaction() as conn:
            return tuple(read_service(conn, household_id, r[0]) for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id', (household_id,)))

    def list_metering_service_configurations(self, household_id: str) -> tuple[HouseholdMeterServiceConfiguration, ...]:
        with self.transaction() as conn:
            result = []
            for row in conn.execute('SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id', (household_id,)):
                service = read_service(conn, household_id, row[0])
                agreement = conn.execute('SELECT household_id,connection_id,origin FROM utility_agreements WHERE service_id=?', (service.service_id,)).fetchone()
                if agreement is None or agreement[0] != household_id:
                    raise HouseholdError('Missing or foreign agreement ownership')
                connection = conn.execute('SELECT household_id,service_type_id FROM utility_connections WHERE connection_id=?', (agreement[1],)).fetchone()
                if connection is not None and connection[0] != household_id:
                    raise HouseholdError('Foreign connection ownership')
                type_row = None if connection is None else conn.execute('SELECT * FROM utility_service_types WHERE service_type_id=?', (connection[1],)).fetchone()
                if agreement[2] == 'explicit' and service.catalog_service_id is None and (connection is None or type_row is None or connection[1] != service.preset_key):
                    raise HouseholdError('Missing or inconsistent explicit service type')
                service_type = None if type_row is None else ServiceType(type_row[0], type_row[1], type_row[2], type_row[3], bool(type_row[4]))
                boundaries = conn.execute("SELECT household_id FROM utility_measurement_bindings WHERE service_id=? AND origin='explicit'", (service.service_id,)).fetchall()
                if any(boundary[0] != household_id for boundary in boundaries):
                    raise HouseholdError('Foreign measurement ownership')
                result.append(HouseholdMeterServiceConfiguration(service, agreement[2], service_type, bool(boundaries)))
            return tuple(result)

    def create_service(self, household_id: str, preset_key: str, title: str, effective_month: str,
                       account_id: str, plan_id: str, *, submission_supplier_account_id: str | None = None,
                       bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0,
                       protect_saved_periods: bool = False) -> HouseholdService:
        validate_month(effective_month)
        preset = BUILT_IN_PRESETS.get(preset_key)
        service = HouseholdService(uuid4().hex, household_id, preset_key, preset.version, required_name(title), sort_order)
        records = tuple(HouseholdComponentBinding(household_id, service.service_id, *b) for b in bindings)
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id, writable=True)
            validate_bindings(conn, service, records)
            reject_removed_meter_sources(conn, household_id, records)
            if protect_saved_periods and next(saved_months(conn, household_id, effective_month), None) is not None:
                raise HouseholdError('Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.')
            conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title,sort_order,revision) VALUES (?,?,?,?,?,?,?)', (service.service_id, household_id, preset_key, preset.version, service.title, sort_order, 0))
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,?,?,0)', (household_id, service.service_id, effective_month, account_id, submission_supplier_account_id, plan_id))
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (household_id, service.service_id, effective_month, 1))
            for b in records:
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (household_id, service.service_id, b.component_key, b.stream_id, b.channel_id))
            configuration.sync_service(conn, household_id, service.service_id)
        return service

    def histories(self, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
        with self.transaction() as conn:
            read_service(conn, household_id, service_id)
            return read_histories(conn, household_id, service_id)

    def resolve_service(self, household_id: str, service_id: str, month: str) -> ResolvedService:
        with self.transaction() as conn:
            return resolve_subscription(conn, household_id, service_id, month)

    def assign_service(self, household_id: str, service_id: str, effective_month: str, account_id: str, plan_id: str,
                       *, expected_revision: int, submission_supplier_account_id: str | None = None) -> HouseholdService:
        validate_month(effective_month)
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            if retired_provider_interval(conn, household_id, service_id, effective_month):
                raise HouseholdError('Цю угоду вже завершено зміною постачальника')
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = read_service(conn, household_id, service_id)
            require_revision(service, expected_revision)
            if service.catalog_service_id is not None:
                raise HouseholdError('Canonical service requires canonical configuration')
            validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id, writable=True)
            assignments, _ = read_histories(conn, household_id, service_id)
            current = resolve_effective(assignments, household_id, service_id, effective_month)
            if (current.account_id, current.plan_id, current.submission_supplier_account_id) == (account_id, plan_id, submission_supplier_account_id):
                return service
            following = min((a.effective_month for a in assignments if a.effective_month > effective_month), default=None)
            if has_saved_charges(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Assignment would change a saved charge')
            today = (self._desktop_clock or date.today)()
            outstanding = outstanding_service_intervals(conn, household_id, service_id, today)
            revision = service.revision + 1
            retain_displaced_account(conn, household_id, service_id, effective_month, account_id)
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,revision=excluded.revision', (household_id, service_id, effective_month, account_id, submission_supplier_account_id, plan_id, revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            configuration.sync_service(conn, household_id, service_id, mutation='assignment', effective_month=effective_month)
            assert_outstanding_service_intervals(conn, household_id, service_id, today, outstanding)
            return read_service(conn, household_id, service_id)

    def set_activity(self, household_id: str, service_id: str, effective_month: str, active: bool, *,
                     expected_revision: int, protect_saved_periods: bool = False) -> HouseholdService:
        validate_month(effective_month)
        if type(active) is not bool:
            raise HouseholdError('Activity must be boolean')
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            if retired_provider_interval(conn, household_id, service_id, effective_month):
                raise HouseholdError('Цю угоду вже завершено зміною постачальника')
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = read_service(conn, household_id, service_id)
            require_revision(service, expected_revision)
            _, history = read_histories(conn, household_id, service_id)
            current = resolve_effective(history, household_id, service_id, effective_month)
            if active:
                require_assignment_open(conn, household_id, service_id, effective_month)
            if current.active == active:
                return service
            following = min((a.effective_month for a in history if a.effective_month > effective_month), default=None)
            if has_saved_charges(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Activity would change a saved charge')
            if active and protect_saved_periods:
                assert_reactivation_preserves_saved_periods(conn, household_id, service_id, effective_month, following)
            prior_collection = (subscription_collection_before(conn, household_id, service_id, effective_month)
                                if not active else {})
            earliest = earliest_desktop_month(self._desktop_clock) if not active else None
            write_activity_boundary(conn, service, effective_month, active)
            finish_collection_change(conn, household_id, prior_collection, earliest)
            return read_service(conn, household_id, service_id)

    def disconnect_service(self, household_id: str, service_id: str, final_month: str, *, expected_revision: int) -> HouseholdService:
        return self.set_activity(household_id, service_id, next_month(final_month), False, expected_revision=expected_revision)

    def replace_bindings(self, household_id: str, service_id: str, bindings: tuple[HouseholdComponentBinding, ...], *, expected_revision: int) -> HouseholdService:
        with self.transaction(write=True) as conn:
            require_household_status(conn, household_id, archived=False)
            service = read_service(conn, household_id, service_id)
            require_revision(service, expected_revision)
            if service.catalog_service_id is not None:
                raise HouseholdError('Canonical service requires canonical configuration')
            validate_bindings(conn, service, bindings)
            previous = set(_preset_bindings(conn, household_id, service_id))
            reject_removed_meter_sources(conn, household_id, set(bindings) - previous)
            if set(bindings) == previous:
                return service
            if conn.execute('SELECT 1 FROM household_charges WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone():
                raise HouseholdError('Saved measurement bindings are pinned')
            conn.execute('DELETE FROM household_component_bindings WHERE household_id=? AND service_id=?', (household_id, service_id))
            for b in bindings:
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (household_id, service_id, b.component_key, b.stream_id, b.channel_id))
            conn.execute('UPDATE household_services SET revision=revision+1 WHERE household_id=? AND service_id=?', (household_id, service_id))
            configuration.sync_service(conn, household_id, service_id, mutation='bindings')
            return read_service(conn, household_id, service_id)

    def quantity_defaults(self, household_id, service_id):
        with self.transaction() as conn:
            return read_quantity_defaults(conn, household_id, service_id)

    def save_quantity_defaults(self, household_id, service_id, expected_revision, values):
        with self.transaction(write=True) as conn:
            service = read_service(conn, household_id, service_id)
            require_revision(service, expected_revision)
            raise HouseholdError('Quantity configuration requires replacement')
