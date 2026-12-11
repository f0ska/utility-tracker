"""Transactional household configuration
legacy configuration is never adopted."""
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import db
import db_utility_configuration as configuration
from adapters.provider_availability import (
    assignment_cutoff,
    ended_canonical_stream,
    list_cutoffs,
    pending_terminal_month,
    require_assignment_open,
    source_consumers,
    source_events,
    subscription_cutoffs,
    terminal_month_before_write,
)
from adapters.sqlite_metering import SQLiteMetering
from application.household_storage import (
    CatalogServiceCommand,
    CatalogServicePreparation,
    HouseholdMeterServiceConfiguration,
    ProviderAvailabilityNotice,
    ProviderCutoffImpact,
    ProviderCutoffPreparation,
    ProviderServiceCommand,
    ProviderServicePreparation,
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
    UtilityAgreementChange,
    UtilityAgreementSetup,
    UtilityCatalogueCommand,
    UtilityCataloguePreparation,
    UtilityConfigurationPreparation,
)
from core.catalog import (
    ChargeKind,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.households import (
    HouseholdAccount,
    HouseholdArchiveError,
    HouseholdComponentBinding,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdPlan,
    HouseholdService,
    PendingFinalReading,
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
from core.metering import (
    ChannelValue,
    MeterEpisode,
    MeteringError,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.metering_records import (
    Household,
    HouseholdManagementRow,
    MeteringStorageError,
    StreamSnapshot,
    Supplier,
    SupplierAccount,
)
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
)
from core.service_presets import BUILT_IN_PRESETS, built_in_service_type_key
from core.services import BillingMode
from core.utility_configuration import (
    CatalogService,
    MeasurementBinding,
    MeterCapability,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceTariffPlan,
    ServiceType,
    TariffMeasurementRole,
    TariffPlan,
    assert_measurement_compatible,
    assert_provider_service_available,
    assert_service_method_compatible,
    effective_provider_cutoff,
)


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HouseholdError('A nonempty name is required')
    return value.strip()


class SQLiteHouseholds:
    def __init__(self, connection_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = db.get_connection,
                 *, desktop_clock: Callable[[], date] | None = None):
        self.connection_factory = connection_factory
        self._desktop_clock = desktop_clock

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

    def create_service_type(self, record: ServiceType) -> None:
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO utility_service_types VALUES (?,?,?,?,?)', (record.service_type_id, record.title, record.measurement_kind, record.revision, record.archived))

    def list_service_types(self) -> tuple[ServiceType, ...]:
        with self.transaction() as conn:
            return tuple(ServiceType(r[0], r[1], r[2], r[3], bool(r[4])) for r in conn.execute('SELECT * FROM utility_service_types ORDER BY title,service_type_id'))

    def create_provider_offering(self, record: ProviderOffering) -> None:
        with self.transaction(write=True) as conn:
            conn.execute('INSERT INTO utility_provider_offerings VALUES (?,?,?,?,?)', (record.offering_id, record.provider_id, record.service_type_id, record.revision, record.active))

    def list_provider_offerings(self) -> tuple[ProviderOffering, ...]:
        with self.transaction() as conn:
            return tuple(ProviderOffering(r[0], r[1], r[2], r[3], bool(r[4])) for r in conn.execute('SELECT * FROM utility_provider_offerings ORDER BY offering_id'))

    def create_utility_plan(self, record: TariffPlan) -> None:
        with self.transaction(write=True) as conn:
            self._create_utility_plan(conn, record)

    def _create_utility_plan(self, conn, record):
        offering = conn.execute('SELECT provider_id,service_type_id,active FROM utility_provider_offerings WHERE offering_id=?', (record.offering_id,)).fetchone()
        if offering is None or not offering[2]:
            raise HouseholdError('Unknown or inactive provider offering')
        plan = HouseholdPlan(record.plan_id, record.name, 'utility:' + offering[1], record.components, offering[0], record.revision)
        self._insert_plan(conn, plan, {r.role_key: r.unit for r in record.measurement_roles})
        conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,service_type_id,offering_id,origin,revision) VALUES (?,?,?,?,'explicit',?)", (record.plan_id, offering[0], offering[1], record.offering_id, record.revision))
        conn.executemany('INSERT INTO utility_plan_roles VALUES (?,?,?,?)', [(record.plan_id, r.role_key, r.title, r.unit) for r in record.measurement_roles])

    def create_service_tariff_plan(self, record: ServiceTariffPlan) -> None:
        with self.transaction(write=True) as conn:
            self._available(conn, record.provider_id, record.catalog_service_id)
            plan = HouseholdPlan(record.plan_id, record.name, 'service', record.components, record.provider_id, record.revision)
            self._insert_plan(conn, plan, {r.role_key: r.unit for r in record.measurement_roles})
            conn.execute("INSERT INTO utility_plan_metadata(plan_id,provider_id,catalog_service_id,origin,revision) VALUES (?,?,?,'explicit',?)", (record.plan_id, record.provider_id, record.catalog_service_id, record.revision))
            conn.executemany('INSERT INTO utility_plan_roles VALUES (?,?,?,?)', [(record.plan_id, r.role_key, r.title, r.unit) for r in record.measurement_roles])

    def _service_tariff_plan(self, conn, identity):
        plan = self._requirement_plan(conn, identity)
        row = conn.execute('SELECT provider_id,catalog_service_id FROM utility_plan_metadata WHERE plan_id=?', (identity,)).fetchone()
        if row is None or row[0] is None or row[1] is None or row[0] != plan.supplier_id:
            raise HouseholdError('Unknown or incompatible provider tariff')
        roles = tuple(TariffMeasurementRole(*r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (identity,)))
        return ServiceTariffPlan(identity, row[0], row[1], plan.name, plan.components, roles, plan.revision)

    def list_service_tariff_plans(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ServiceTariffPlan, ...]:
        with self.transaction() as conn:
            result = []
            for (identity,) in conn.execute('SELECT plan_id FROM utility_plan_metadata WHERE provider_id IS NOT NULL AND (? IS NULL OR provider_id=?) AND (? IS NULL OR catalog_service_id=?) ORDER BY plan_id', (provider_id, provider_id, catalog_service_id, catalog_service_id)):
                try:
                    result.append(self._service_tariff_plan(conn, identity))
                except HouseholdError:
                    continue
            return tuple(result)

    def list_catalog_services(self):
        with self.transaction() as conn:
            return tuple(CatalogService(r[0], r[1], r[2], bool(r[3])) for r in conn.execute('SELECT catalog_service_id,title,revision,archived FROM utility_catalog_services ORDER BY catalog_service_id'))

    def _catalog_service_state(self, conn, command):
        record = command.record
        row = conn.execute('SELECT catalog_service_id,title,revision,archived FROM utility_catalog_services WHERE catalog_service_id=?', (record.catalog_service_id,)).fetchone()
        if (row is None) != (command.expected_revision is None) or (row is not None and row[2] != command.expected_revision):
            raise HouseholdConflictError('Catalogue service revision changed')
        return CatalogServicePreparation(command, (('service', tuple(row) if row else None),))

    def prepare_catalog_service(self, command: CatalogServiceCommand):
        with self.transaction() as conn:
            return self._catalog_service_state(conn, command)

    def commit_catalog_service(self, expected: CatalogServicePreparation):
        with self.transaction(write=True) as conn:
            if self._catalog_service_state(conn, expected.command) != expected:
                raise HouseholdConflictError('Catalogue service preparation changed')
            return self._write_catalog_service(conn, expected)

    @staticmethod
    def _write_catalog_service(conn, expected: CatalogServicePreparation) -> CatalogService:
        record = expected.command.record
        if expected.command.expected_revision is None:
            if record.revision != 0:
                raise HouseholdError('New catalogue revision must be zero')
            conn.execute('INSERT INTO utility_catalog_services VALUES (?,?,?,?)', (record.catalog_service_id, record.title, 0, record.archived))
            return record
        current = cast(Any, expected.configuration[0][1])
        if (record.title, record.archived) == (current[1], bool(current[3])):
            return CatalogService(current[0], current[1], current[2], bool(current[3]))
        result = replace(record, revision=current[2] + 1)
        conn.execute('UPDATE utility_catalog_services SET title=?,revision=?,archived=? WHERE catalog_service_id=?', (result.title, result.revision, result.archived, result.catalog_service_id))
        return result

    def save_catalog_service_with_providers(
        self, command: CatalogServiceCommand, existing_provider_ids: tuple[str, ...],
        new_provider_names: tuple[str, ...],
    ) -> CatalogService:
        if command.expected_revision is None and not (existing_provider_ids or new_provider_names):
            raise HouseholdError('Виберіть хоча б одного постачальника')
        new_providers = tuple(Supplier(uuid4().hex, _name(name)) for name in new_provider_names)
        service_id = command.record.catalog_service_id
        with self.transaction(write=True) as conn:
            expected = self._catalog_service_state(conn, command)
            current = cast(tuple[Any, ...] | None, expected.configuration[0][1])
            if command.record.archived or (current is not None and current[3]):
                raise HouseholdError('Послугу архівовано')

            additional_ids = []
            for provider_id in dict.fromkeys(existing_provider_ids):
                row = conn.execute("""
                    SELECT membership.active FROM metering_suppliers AS provider
                    LEFT JOIN utility_provider_services AS membership
                      ON membership.provider_id = provider.supplier_id AND membership.catalog_service_id = ?
                    WHERE provider.supplier_id = ?
                    """, (service_id, provider_id)).fetchone()
                if row is None:
                    raise HouseholdError('Постачальника не знайдено')
                if row[0] == 0:
                    raise HouseholdError('Постачальник більше не надає цю послугу')
                if row[0] is None:
                    additional_ids.append(provider_id)

            service = self._write_catalog_service(conn, expected)
            conn.executemany('INSERT INTO metering_suppliers VALUES (?,?)',
                             [(provider.supplier_id, provider.name) for provider in new_providers])
            additional_ids.extend(provider.supplier_id for provider in new_providers)
            conn.executemany('INSERT INTO utility_provider_services VALUES (?,?,1,0)',
                             [(provider_id, service_id) for provider_id in additional_ids])
            return service

    def list_provider_services(self, provider_id=None, catalog_service_id=None):
        with self.transaction() as conn:
            return tuple(ProviderService(r[0], r[1], bool(r[2]), r[3]) for r in conn.execute('SELECT provider_id,catalog_service_id,active,revision FROM utility_provider_services WHERE (? IS NULL OR provider_id=?) AND (? IS NULL OR catalog_service_id=?) ORDER BY provider_id,catalog_service_id', (provider_id, provider_id, catalog_service_id, catalog_service_id)))

    def list_provider_cutoffs(self) -> tuple[ProviderCutoff, ...]:
        with self.transaction() as conn:
            return list_cutoffs(conn)

    def list_available_provider_services(self, catalog_service_id: str, month: str) -> tuple[ProviderService, ...]:
        validate_month(month)
        with self.transaction() as conn:
            cutoffs = list_cutoffs(conn)
            rows = conn.execute("""
                SELECT m.provider_id,m.catalog_service_id,m.revision FROM utility_provider_services m
                JOIN utility_catalog_services c USING(catalog_service_id)
                WHERE m.catalog_service_id=? AND m.active=1 AND c.archived=0 ORDER BY m.provider_id
            """, (catalog_service_id,))
            return tuple(ProviderService(provider, service, True, revision)
                         for provider, service, revision in rows
                         if (cutoff := effective_provider_cutoff(cutoffs, provider, service)) is None or month < cutoff)

    @staticmethod
    def _availability_boundaries(conn, household, service):
        return {r[0] for r in conn.execute("""
            SELECT effective_month FROM household_assignments WHERE household_id=? AND service_id=?
            UNION SELECT effective_month FROM household_activity WHERE household_id=? AND service_id=?
        """, (household, service, household, service))}

    def _cutoff_state(self, conn, cutoff):
        existing = list_cutoffs(conn)
        if any((c.provider_id, c.catalog_service_id) == (cutoff.provider_id, cutoff.catalog_service_id)
               for c in existing):
            raise HouseholdConflictError('Provider availability cutoff already exists')
        target = conn.execute('SELECT * FROM metering_suppliers WHERE supplier_id=?', (cutoff.provider_id,)).fetchone()
        if target is None:
            raise HouseholdError('Unknown provider')
        if cutoff.catalog_service_id is None:
            memberships = tuple(tuple(row) for row in conn.execute(
                'SELECT * FROM utility_provider_services WHERE provider_id=? ORDER BY catalog_service_id',
                (cutoff.provider_id,),
            ))
        else:
            row = conn.execute("""
                SELECT m.*,c.title,c.revision,c.archived FROM utility_provider_services m
                JOIN utility_catalog_services c USING(catalog_service_id)
                WHERE provider_id=? AND catalog_service_id=?
            """, (cutoff.provider_id, cutoff.catalog_service_id)).fetchone()
            if row is None:
                raise HouseholdError('Unknown provider service')
            memberships = (tuple(row),)
        relevant = tuple(c for c in existing if c.provider_id == cutoff.provider_id
                         and (cutoff.catalog_service_id is None or c.catalog_service_id is None))
        authority: list[object] = [tuple(target), memberships, relevant, self._earliest_desktop_month()]
        affected_streams = set()
        affected = []
        for home, name, service, title, revision in conn.execute("""
            SELECT DISTINCT h.household_id,h.name,s.service_id,s.title,s.revision
            FROM household_assignments a JOIN household_services s USING(household_id,service_id)
            JOIN metering_households h USING(household_id)
            WHERE a.provider_id=? AND a.billing_method IS NOT NULL
                AND (? IS NULL OR s.catalog_service_id=?) ORDER BY h.household_id,s.service_id
        """, (cutoff.provider_id, cutoff.catalog_service_id, cutoff.catalog_service_id)):
            points = self._availability_boundaries(conn, home, service) | {cutoff.cutoff_month}

            def newly_excluded(month):
                after = assignment_cutoff(conn, home, service, month, (*existing, cutoff))
                return (after is not None and month >= after
                        and self._service_collecting(conn, home, service, month))

            first = next((month for month in sorted(points) if newly_excluded(month)), None)
            if first is None:
                continue
            if any(newly_excluded(row[0]) for row in conn.execute(
                'SELECT month FROM household_charges WHERE household_id=? AND service_id=? AND month>=?',
                (home, service, first),
            )):
                raise HouseholdError(f'Provider cutoff affects a saved charge for {title}')
            affected.append(ProviderCutoffImpact(home, name, service, title, first))
            authority.append((home, service, revision, tuple(sorted(points))))
            affected_streams.update((home, stream) for stream in self._subscription_streams(conn, home, service))
        for home, stream in sorted(affected_streams):
            consumers = tuple((self._service(conn, home, service), subscription_cutoffs(conn, home, service))
                              for service in self._source_consumers(conn, home, stream))
            authority.append((home, stream, SQLiteMetering._load(conn, stream), consumers))
        return ProviderCutoffPreparation(cutoff, tuple(affected), tuple(authority))

    def prepare_provider_cutoff(self, cutoff: ProviderCutoff) -> ProviderCutoffPreparation:
        with self.transaction() as conn:
            return self._cutoff_state(conn, cutoff)

    def commit_provider_cutoff(self, expected: ProviderCutoffPreparation) -> ProviderCutoff:
        with self.transaction(write=True) as conn:
            cutoff = expected.cutoff
            if self._cutoff_state(conn, cutoff) != expected:
                raise HouseholdConflictError('Provider cutoff impact changed')
            by_household = {}
            for affected in expected.affected:
                streams = by_household.setdefault(affected.household_id, set())
                streams.update(self._subscription_streams(conn, affected.household_id, affected.service_id))
            collection = {
                home: self._streams_collection_before(conn, home, streams, cutoff.cutoff_month)
                for home, streams in by_household.items()
            }
            if cutoff.catalog_service_id is None:
                conn.execute('INSERT INTO utility_provider_cutoffs VALUES (?,?)', (cutoff.provider_id, cutoff.cutoff_month))
            else:
                conn.execute('INSERT INTO utility_provider_service_cutoffs VALUES (?,?,?)',
                             (cutoff.provider_id, cutoff.catalog_service_id, cutoff.cutoff_month))
            earliest = self._earliest_desktop_month()
            for home, before in collection.items():
                self._finish_collection_change(conn, home, before, earliest, provider_cutoff=True)
            return cutoff

    def provider_availability_notices(self, household_id: str) -> tuple[ProviderAvailabilityNotice, ...]:
        from db_household_migration import (
            household_cutover_month,
            is_imported_placeholder,
        )
        horizon = self._earliest_desktop_month()
        if horizon is None:
            return ()
        with self.transaction() as conn:
            self._require_household_status(conn, household_id, archived=False)
            horizon = max(horizon, household_cutover_month(conn, household_id) or horizon)
            cutoffs = list_cutoffs(conn)
            frozen = {row[0] for row in conn.execute(
                'SELECT month FROM household_periods WHERE household_id=? AND month>=?', (household_id, horizon),
            ) if not is_imported_placeholder(conn, household_id, row[0])}
            notices = []
            for service, title, revision in conn.execute(
                'SELECT service_id,title,revision FROM household_services WHERE household_id=? ORDER BY sort_order,service_id',
                (household_id,),
            ):
                points = {horizon, *self._availability_boundaries(conn, household_id, service)}
                points.update(c.cutoff_month for c in cutoffs)
                points.update(next_month(m) for m in frozen if m != '9999-12')
                by_provider: dict[str, ProviderAvailabilityNotice] = {}
                for month in sorted(points):
                    if month < horizon:
                        continue
                    cutoff = assignment_cutoff(conn, household_id, service, month, cutoffs)
                    if cutoff is None or month < cutoff:
                        continue
                    activity = conn.execute(
                        'SELECT active FROM household_activity WHERE household_id=? AND service_id=? '
                        'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
                        (household_id, service, month),
                    ).fetchone()
                    if activity is None or not activity[0]:
                        continue
                    provider, name = conn.execute("""
                        SELECT provider_id,name FROM household_assignments a
                        JOIN metering_suppliers p ON p.supplier_id=a.provider_id
                        WHERE household_id=? AND service_id=? AND effective_month<=?
                        ORDER BY effective_month DESC LIMIT 1
                    """, (household_id, service, month)).fetchone()
                    current = by_provider.get(provider)
                    switch = current.switch_month if current else None
                    cessation = current.cessation_month if current else None
                    if month not in frozen:
                        assignment_end = self._next_service_event(conn, 'household_assignments', household_id, service, month)
                        if switch is None and not any(m >= month and (assignment_end is None or m < assignment_end) for m in frozen):
                            switch = month
                        activity_end = self._next_service_event(conn, 'household_activity', household_id, service, month)
                        if cessation is None and not self._saved_affected(conn, household_id, service, month, activity_end):
                            cessation = month
                    by_provider[provider] = ProviderAvailabilityNotice(
                        household_id, service, revision, title, provider, name, cutoff, switch, cessation,
                    )
                notices.extend(by_provider.values())
            return tuple(notices)

    @staticmethod
    def _next_service_event(conn: sqlite3.Connection, table: str, household_id: str, service_id: str, month: str) -> str | None:
        return conn.execute(
            f'SELECT min(effective_month) FROM {table} WHERE household_id=? AND service_id=? AND effective_month>?',
            (household_id, service_id, month),
        ).fetchone()[0]

    def _provider_service_state(self, conn, command):
        r = command.record
        provider = conn.execute('SELECT supplier_id,name FROM metering_suppliers WHERE supplier_id=?', (r.provider_id,)).fetchone()
        service = conn.execute('SELECT * FROM utility_catalog_services WHERE catalog_service_id=?', (r.catalog_service_id,)).fetchone()
        row = conn.execute('SELECT * FROM utility_provider_services WHERE provider_id=? AND catalog_service_id=?', (r.provider_id, r.catalog_service_id)).fetchone()
        if provider is None or service is None:
            raise HouseholdError('Unknown provider or catalogue service')
        if (row is None) != (command.expected_revision is None) or (row is not None and row[3] != command.expected_revision):
            raise HouseholdConflictError('Provider service revision changed')
        return ProviderServicePreparation(command, (('provider', tuple(provider)), ('service', tuple(service)), ('membership', tuple(row) if row else None)))

    def prepare_provider_service(self, command: ProviderServiceCommand):
        with self.transaction() as conn:
            return self._provider_service_state(conn, command)

    def commit_provider_service(self, expected: ProviderServicePreparation):
        with self.transaction(write=True) as conn:
            if self._provider_service_state(conn, expected.command) != expected:
                raise HouseholdConflictError('Provider service preparation changed')
            r = expected.command.record
            row = cast(Any, expected.configuration[2][1])
            if row is None:
                if r.revision != 0:
                    raise HouseholdError('New membership revision must be zero')
                conn.execute('INSERT INTO utility_provider_services VALUES (?,?,?,0)', (r.provider_id, r.catalog_service_id, r.active))
                return r
            if bool(row[2]) == r.active:
                return ProviderService(row[0], row[1], bool(row[2]), row[3])
            result = replace(r, revision=row[3] + 1)
            conn.execute('UPDATE utility_provider_services SET active=?,revision=? WHERE provider_id=? AND catalog_service_id=?', (result.active, result.revision, result.provider_id, result.catalog_service_id))
            return result

    @staticmethod
    def _available(conn, provider_id, catalog_service_id, month=None):
        p = conn.execute('SELECT supplier_id,name FROM metering_suppliers WHERE supplier_id=?', (provider_id,)).fetchone()
        s = conn.execute('SELECT catalog_service_id,title,revision,archived FROM utility_catalog_services WHERE catalog_service_id=?', (catalog_service_id,)).fetchone()
        m = conn.execute('SELECT provider_id,catalog_service_id,active,revision FROM utility_provider_services WHERE provider_id=? AND catalog_service_id=?', (provider_id, catalog_service_id)).fetchone()
        if p is None or s is None or m is None:
            raise HouseholdError('Provider service configuration required')
        assert_provider_service_available(CatalogService(s[0], s[1], s[2], bool(s[3])), ProviderService(m[0], m[1], bool(m[2]), m[3]), Supplier(*p))
        if month is not None:
            cutoff = effective_provider_cutoff(list_cutoffs(conn), provider_id, catalog_service_id)
            if cutoff is not None and month >= cutoff:
                raise HouseholdError(f'Provider service is unavailable from {cutoff}')
        return s

    def _service_state(self, conn, command):
        from db_household_migration import assert_cutover
        household, month = command.household_id, command.effective_month
        assert_cutover(conn, household, month)
        self._require_household_status(conn, household, archived=False)
        service = None if isinstance(command, ServiceSetup) else self._service(conn, household, command.service_id)
        catalog_id = command.catalog_service_id if service is None else (service.catalog_service_id or command.catalog_service_id)
        if catalog_id is None:
            raise HouseholdError('Catalogue service configuration required')
        if service is not None and service.catalog_service_id is not None and command.catalog_service_id not in (None, service.catalog_service_id):
            raise HouseholdError('Subscription catalogue service cannot change')
        if service is not None and service.catalog_service_id is None:
            evidence = conn.execute('''SELECT p.catalog_service_id FROM household_assignments a
                JOIN utility_plan_metadata p ON p.plan_id=a.plan_id
                WHERE a.household_id=? AND a.service_id=? AND p.catalog_service_id IS NOT NULL
                UNION SELECT catalog_service_id FROM household_charges
                WHERE household_id=? AND service_id=? AND catalog_service_id IS NOT NULL''', (household, service.service_id, household, service.service_id))
            if any(row[0] != catalog_id for row in evidence):
                raise HouseholdError('Catalogue service conflicts with historical evidence')
        self._available(conn, command.provider_id, catalog_id, month)
        account = conn.execute('SELECT s.supplier_id FROM household_accounts a JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.household_id=? AND a.account_id=? AND s.household_id=?', (household, command.account_id, household)).fetchone()
        if account is None or account[0] != command.provider_id:
            raise HouseholdError('Provider and household account disagree')
        if command.submission_supplier_account_id is not None:
            self._supplier_account(conn, household, command.submission_supplier_account_id)
        plan = self._service_tariff_plan(conn, command.plan_id) if command.plan_id else None
        assert_service_method_compatible(command.billing_method, plan, command.provider_id, catalog_id)
        if any(b.effective_month != month for b in command.bindings):
            raise HouseholdError('Measurement boundary differs from command')
        if service is not None and any(b.agreement_id != service.service_id for b in command.bindings):
            raise HouseholdError('Foreign measurement agreement')
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE s.household_id=?', (household,)))
        if plan is not None:
            assert_measurement_compatible(plan, command.bindings, capabilities)
        for b in command.bindings:
            for source in b.sources:
                assert_household_stream(conn, household, source.stream_id)
        saved = tuple(self._saved_months(conn, household, month))
        if service is None and saved:
            raise HouseholdError('New service affects saved household months')
        if service is not None:
            next_event = conn.execute('SELECT min(effective_month) FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month>?', (household, service.service_id, month)).fetchone()[0]
            if any(next_event is None or m < next_event for m in saved):
                current = self._resolve_service(conn, household, service.service_id, month)
                if self._canonical_semantics(current) != self._command_semantics(command):
                    raise HouseholdError('Configuration change affects saved month')
            events = {month, *saved}
            for table in ('household_assignments', 'household_activity', 'utility_measurement_bindings'):
                events.update(r[0] for r in conn.execute(f'SELECT effective_month FROM {table} WHERE household_id=? AND service_id=? AND effective_month>?', (household, service.service_id, month)))
            assignments, _ = self._histories(conn, household, service.service_id)
            for event in sorted(events):
                later = next_event is not None and event >= next_event
                assignment = resolve_effective(assignments, household, service.service_id, event)
                event_plan_id = assignment.plan_id if later else command.plan_id
                if event_plan_id is None:
                    if event in saved and self._measurement_bindings(conn, household, service.service_id, event):
                        raise HouseholdError('Configuration change affects saved month')
                    continue
                event_plan = self._requirement_plan(conn, event_plan_id)
                bindings = []
                for component in event_plan.components:
                    if component.kind is not ChargeKind.METERED:
                        continue
                    boundary = conn.execute('SELECT effective_month,role_key,operation FROM utility_measurement_bindings WHERE household_id=? AND service_id=? AND component_key=? AND effective_month>? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (household, service.service_id, component.key, month, event)).fetchone()
                    if boundary is None:
                        replacement = next((b for b in command.bindings if b.component_key == component.key), None)
                        if replacement is None:
                            raise HouseholdError('Incomplete future measurement interval')
                        bindings.append(replacement)
                    else:
                        sources = tuple(MeterCapability(*r) for r in conn.execute('SELECT t.stream_id,t.channel_id,c.unit FROM utility_source_terms t JOIN metering_channels c USING(stream_id,channel_id) WHERE t.service_id=? AND t.component_key=? AND t.effective_month=? ORDER BY t.stream_id,t.channel_id', (service.service_id, component.key, boundary[0])))
                        bindings.append(MeasurementBinding(service.service_id, component.key, boundary[1], boundary[0], sources, boundary[2]))
                assert_measurement_compatible(event_plan, tuple(replace(b, effective_month=event) for b in bindings), capabilities)
                if event in saved and self._binding_semantics(tuple(bindings)) != self._binding_semantics(self._measurement_bindings(conn, household, service.service_id, event)):
                    raise HouseholdError('Configuration change affects saved month')
        state: list[tuple[object, ...]] = [('command', command)]
        for table in ('household_services', 'household_assignments', 'household_activity', 'household_accounts', 'household_periods', 'utility_agreements', 'utility_assignment_metadata', 'utility_measurement_bindings', 'household_component_bindings', 'metering_streams'):
            state.append(self._rows(conn, table, 'household_id', {household}))
        state.append(self._rows(conn, 'household_charges', 'household_id', {household}))
        plans = {r[0] for r in conn.execute('SELECT plan_id FROM household_assignments WHERE household_id=? AND plan_id IS NOT NULL', (household,))} | ({command.plan_id} - {None})
        providers = {r[0] for r in conn.execute('SELECT provider_id FROM household_assignments WHERE household_id=? AND provider_id IS NOT NULL', (household,))} | {command.provider_id}
        for table, key, ids in (('metering_suppliers','supplier_id',providers), ('utility_catalog_services','catalog_service_id',{catalog_id}), ('utility_provider_services','catalog_service_id',{catalog_id}), ('metering_supplier_accounts','household_id',{household}), ('household_plans','plan_id',plans), ('household_plan_components','plan_id',plans), ('household_plan_rates','plan_id',plans), ('utility_plan_metadata','plan_id',plans), ('utility_plan_roles','plan_id',plans)):
            state.append(self._rows(conn, table, key, ids))
        streams = {r[0] for r in conn.execute('SELECT stream_id FROM metering_streams WHERE household_id=?', (household,))}
        for table in ('metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities', 'household_stream_collection'):
            state.append(self._rows(conn, table, 'stream_id', streams))
        ids = {r[0] for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=?', (household,))}
        pertinent_cutoffs = {c for identity in ids for c in subscription_cutoffs(conn, household, identity)}
        pertinent_cutoffs.update(c for c in list_cutoffs(conn) if c.provider_id == command.provider_id
                                 and c.catalog_service_id in (None, catalog_id))
        state.append(('provider_cutoffs', frozenset(pertinent_cutoffs)))
        state.append(self._rows(conn, 'utility_source_terms', 'service_id', ids))
        state.extend(('snapshot', stream, SQLiteMetering._load(conn, stream)) for stream in sorted(streams))
        return ServiceConfigurationPreparation(command, service.revision if service else None, tuple(state))

    def _canonical_semantics(self, resolved):
        a = resolved.assignment
        return (a.account_id, a.provider_id, a.billing_method, a.plan_id, a.submission_supplier_account_id, self._binding_semantics(resolved.measurement_bindings or ()))

    def _command_semantics(self, command):
        return (command.account_id, command.provider_id, command.billing_method, command.plan_id, command.submission_supplier_account_id, self._binding_semantics(command.bindings))

    def prepare_service(self, command: ServiceSetup | ServiceChange):
        with self.transaction() as conn:
            return self._service_state(conn, command)

    def commit_service(self, expected: ServiceConfigurationPreparation):
        return self._commit_service(expected, check_gains=True)

    def _commit_service(self, expected: ServiceConfigurationPreparation, *, check_gains: bool):
        with self.transaction(write=True) as conn:
            command = expected.command
            if self._service_state(conn, command) != expected:
                raise HouseholdConflictError('Service preparation changed')
            household, month = command.household_id, command.effective_month
            if isinstance(command, ServiceSetup):
                identity = uuid4().hex
                title = _name(command.title or conn.execute('SELECT title FROM utility_catalog_services WHERE catalog_service_id=?', (command.catalog_service_id,)).fetchone()[0])
                conn.execute('INSERT INTO household_services(service_id,household_id,title,sort_order,catalog_service_id) VALUES (?,?,?,?,?)', (identity, household, title, command.sort_order, command.catalog_service_id))
                conn.execute("INSERT INTO utility_agreements(service_id,household_id,connection_id,origin,revision) VALUES (?,?,NULL,'explicit',0)", (identity, household))
                conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (household, identity, month, 1))
                conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,1,'explicit')", (household, identity, month))
                revision, assignment_changed = 0, True
            else:
                identity = command.service_id
                current = self._resolve_service(conn, household, identity, month)
                repairing = current.service.catalog_service_id is None
                if not repairing and self._canonical_semantics(current) == self._command_semantics(command):
                    return current.service
                assignment_changed = repairing or self._canonical_semantics(current)[:5] != self._command_semantics(command)[:5]
                assert expected.service_revision is not None
                revision = expected.service_revision + 1
                if repairing:
                    conn.execute('UPDATE household_services SET catalog_service_id=? WHERE household_id=? AND service_id=? AND catalog_service_id IS NULL', (command.catalog_service_id, household, identity))
            earliest = self._earliest_desktop_month() if isinstance(command, ServiceChange) else None
            prior_collection = (self._collection_before(conn, household, identity, month)
                                if isinstance(command, ServiceChange) else {})
            gain_horizon = earliest if check_gains else None
            prior_use = self._service_use_before(conn, household, identity, month, command.bindings)
            if assignment_changed:
                conn.execute('''INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,provider_id,billing_method,revision) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,provider_id=excluded.provider_id,billing_method=excluded.billing_method,revision=excluded.revision''', (household, identity, month, command.account_id, command.submission_supplier_account_id, command.plan_id, command.provider_id, command.billing_method, revision))
                configuration.write_assignment_boundary(conn, household, identity, month, None, command.account_id, command.plan_id)
            configuration.write_measurement_boundary(conn, household, identity, month, command.bindings)
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
            conn.execute('UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
            self._check_gained_streams(conn, household, identity, prior_use, gain_horizon)
            self._finish_collection_change(conn, household, prior_collection, earliest)
            return self._service(conn, household, identity)

    def configure_utility(self, setup: UtilityAgreementSetup) -> HouseholdService:
        return self.commit_utility(self.prepare_utility(setup))

    def _configure_utility(self, conn, setup):
        service_id = uuid4().hex
        from db_household_migration import assert_cutover
        assert_cutover(conn, setup.household_id, setup.effective_month)
        self._validate_utility_intervals(conn, setup)
        ownership = conn.execute('SELECT o.provider_id FROM utility_provider_offerings o JOIN utility_service_types t USING(service_type_id) JOIN utility_plan_metadata p USING(offering_id) WHERE o.offering_id=? AND o.service_type_id=? AND p.plan_id=? AND o.active=1 AND t.archived=0', (setup.offering_id, setup.service_type_id, setup.plan_id)).fetchone()
        account = conn.execute('SELECT s.supplier_id FROM household_accounts a JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.household_id=? AND a.account_id=?', (setup.household_id, setup.account_id)).fetchone()
        if ownership is None or account is None or ownership[0] != account[0]:
            raise HouseholdError('Type, tariff, provider and personal account disagree')
        tariff = self._utility_plan(conn, setup.plan_id)
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE s.household_id=?', (setup.household_id,)))
        if any(b.effective_month != setup.effective_month for b in setup.bindings):
            raise HouseholdError('Measurement boundary differs from agreement')
        assert_measurement_compatible(tariff, setup.bindings, capabilities)
        for stream in {source.stream_id for binding in setup.bindings for source in binding.sources}:
            assert_household_stream(conn, setup.household_id, stream)
        connection_id = uuid4().hex
        conn.execute('INSERT OR IGNORE INTO utility_connections VALUES (?,?,?)', (connection_id, setup.household_id, setup.service_type_id))
        connection_id = conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?', (setup.household_id, setup.service_type_id)).fetchone()[0]
        title = _name(setup.title)
        conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title,sort_order,revision) VALUES (?,?,?,?,?,0,0)', (service_id, setup.household_id, setup.service_type_id, 1, title))
        conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,NULL,?,0)', (setup.household_id, service_id, setup.effective_month, setup.account_id, setup.plan_id))
        conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (setup.household_id, service_id, setup.effective_month, 1))
        conn.execute("INSERT INTO utility_agreements VALUES (?,?,?,'explicit',0)", (service_id, setup.household_id, connection_id))
        conn.execute("INSERT INTO utility_assignment_metadata VALUES (?,?,?,?,?,?,'explicit')", (setup.household_id, service_id, setup.effective_month, setup.offering_id, setup.account_id, setup.plan_id))
        conn.execute("INSERT INTO utility_activity_metadata VALUES (?,?,?,1,'explicit')", (setup.household_id, service_id, setup.effective_month))
        configuration.sync_account(conn, setup.account_id)
        for binding in setup.bindings:
            conn.execute("INSERT INTO utility_measurement_bindings VALUES (?,?,?,?,?,?,'explicit')", (setup.household_id, service_id, binding.component_key, setup.effective_month, binding.role_key, binding.operation))
            for source in binding.sources:
                metadata = conn.execute('SELECT service_type_id,origin FROM utility_meter_metadata WHERE stream_id=?', (source.stream_id,)).fetchone()
                if metadata is None:
                    configuration.sync_stream(conn, source.stream_id)
                conn.execute('UPDATE utility_meter_metadata SET service_type_id=? WHERE stream_id=? AND service_type_id IS NULL', (setup.service_type_id, source.stream_id))
                conn.execute('INSERT INTO utility_source_terms VALUES (?,?,?,?,?)', (service_id, binding.component_key, setup.effective_month, source.stream_id, source.channel_id))
        return self._service(conn, setup.household_id, service_id)

    @staticmethod
    def _rows(conn, table, column, identities):
        """Retain presence and exact values, in a deterministic immutable order."""
        identities = tuple(sorted(set(identities)))
        if not identities:
            return (table, ())
        marks = ','.join('?' for _ in identities)
        rows = tuple(sorted((tuple(r) for r in conn.execute(f'SELECT * FROM {table} WHERE {column} IN ({marks})', identities)), key=repr))
        return (table, rows)

    def _utility_plan(self, conn, identity):
        plan = self._plan(conn, identity)
        row = conn.execute("SELECT p.service_type_id,p.offering_id,o.provider_id,o.service_type_id FROM utility_plan_metadata p JOIN utility_provider_offerings o USING(offering_id) WHERE p.plan_id=?", (identity,)).fetchone()
        if row is None or row[0] != row[3] or plan.supplier_id != row[2] or plan.structure_signature != 'utility:' + row[0]:
            raise HouseholdError('Plan is not an explicit compatible utility tariff')
        roles = tuple(TariffMeasurementRole(*r) for r in conn.execute('SELECT role_key,title,unit FROM utility_plan_roles WHERE plan_id=? ORDER BY role_key', (identity,)))
        units = {r[0]: r[1] for r in conn.execute('SELECT component_key,measurement_unit FROM household_plan_components WHERE plan_id=?', (identity,))}
        if any(c.kind is ChargeKind.METERED and units[c.key] != c.unit for c in plan.components):
            raise HouseholdError('Incompatible persisted measurement requirements')
        return TariffPlan(identity, row[1], plan.name, plan.components, roles, plan.revision)

    def list_utility_plans(self, offering_id: str | None = None) -> tuple[TariffPlan, ...]:
        with self.transaction() as conn:
            result = []
            for (identity,) in conn.execute('SELECT plan_id FROM utility_plan_metadata WHERE offering_id IS NOT NULL ORDER BY plan_id'):
                try:
                    plan = self._utility_plan(conn, identity)
                except HouseholdError:
                    continue
                if offering_id is None or plan.offering_id == offering_id:
                    result.append(plan)
            return tuple(result)

    def _catalogue_state(self, conn, command):
        types = {'create_type': ServiceType, 'update_type': ServiceType,
                 'create_offering': ProviderOffering, 'update_offering': ProviderOffering,
                 'create_plan': TariffPlan}
        if command.operation not in types or type(command.record) is not types[command.operation]:
            raise HouseholdError('Invalid catalogue operation or record')
        record = command.record
        type_ids, offering_ids, provider_ids, plan_ids = set(), set(), set(), set()
        if isinstance(record, ServiceType):
            type_ids.add(record.service_type_id)
            table, key, identity = 'utility_service_types', 'service_type_id', record.service_type_id
        elif isinstance(record, ProviderOffering):
            type_ids.add(record.service_type_id)
            provider_ids.add(record.provider_id)
            offering_ids.add(record.offering_id)
            table, key, identity = 'utility_provider_offerings', 'offering_id', record.offering_id
            if conn.execute('SELECT 1 FROM metering_suppliers WHERE supplier_id=?', (record.provider_id,)).fetchone() is None:
                raise HouseholdError('Unknown provider')
            selected = conn.execute('SELECT archived FROM utility_service_types WHERE service_type_id=?', (record.service_type_id,)).fetchone()
            if selected is None or (command.operation.startswith('create') and selected[0]):
                raise HouseholdError('Unknown or archived type')
            pair = conn.execute('SELECT offering_id FROM utility_provider_offerings WHERE provider_id=? AND service_type_id=?', (record.provider_id, record.service_type_id)).fetchone()
            if command.operation == 'create_offering' and pair is not None:
                raise HouseholdConflictError('Provider already offers this type')
        else:
            plan_ids.add(record.plan_id)
            offering_ids.add(record.offering_id)
            table, key, identity = 'household_plans', 'plan_id', record.plan_id
            offering = conn.execute('SELECT service_type_id,provider_id,active FROM utility_provider_offerings WHERE offering_id=?', (record.offering_id,)).fetchone()
            if offering is None or not offering[2]:
                raise HouseholdError('Unknown or inactive offering')
            type_ids.add(offering[0])
            provider_ids.add(offering[1])
            if conn.execute('SELECT archived FROM utility_service_types WHERE service_type_id=?', (offering[0],)).fetchone()[0]:
                raise HouseholdError('Archived type')
        existing = conn.execute(f'SELECT * FROM {table} WHERE {key}=?', (identity,)).fetchone()
        if command.operation.startswith('create'):
            if existing is not None or record.revision != 0:
                raise HouseholdConflictError('Catalogue identity exists or revision is not zero')
        else:
            if existing is None or record.revision != existing['revision']:
                raise HouseholdConflictError('Catalogue revision changed')
            if isinstance(record, ServiceType) and record.measurement_kind != existing['measurement_kind']:
                raise HouseholdError('Measurement kind is immutable')
            if isinstance(record, ProviderOffering) and (record.provider_id, record.service_type_id) != (existing['provider_id'], existing['service_type_id']):
                raise HouseholdError('Offering ownership is immutable')
        return (("command", command), self._rows(conn, 'utility_service_types', 'service_type_id', type_ids),
                self._rows(conn, 'utility_provider_offerings', 'offering_id', offering_ids),
                self._rows(conn, 'metering_suppliers', 'supplier_id', provider_ids),
                *(self._rows(conn, t, 'plan_id', plan_ids) for t in ('household_plans', 'household_plan_components', 'household_plan_rates', 'utility_plan_roles', 'utility_plan_metadata')))

    def prepare_catalogue(self, command: UtilityCatalogueCommand) -> UtilityCataloguePreparation:
        with self.transaction() as conn:
            return UtilityCataloguePreparation(command, self._catalogue_state(conn, command))

    def commit_catalogue(self, expected: UtilityCataloguePreparation) -> ServiceType | ProviderOffering | TariffPlan:
        with self.transaction(write=True) as conn:
            if self._catalogue_state(conn, expected.command) != expected.configuration:
                raise HouseholdConflictError('Catalogue preparation changed')
            record = expected.command.record
            operation = expected.command.operation
            if operation == 'create_type':
                assert isinstance(record, ServiceType)
                conn.execute('INSERT INTO utility_service_types VALUES (?,?,?,?,?)', (record.service_type_id, record.title, record.measurement_kind, record.revision, record.archived))
            elif operation == 'update_type':
                assert isinstance(record, ServiceType)
                conn.execute('UPDATE utility_service_types SET title=?,archived=?,revision=revision+1 WHERE service_type_id=?', (record.title, record.archived, record.service_type_id))
            elif operation == 'create_offering':
                assert isinstance(record, ProviderOffering)
                conn.execute('INSERT INTO utility_provider_offerings VALUES (?,?,?,?,?)', (record.offering_id, record.provider_id, record.service_type_id, record.revision, record.active))
            elif operation == 'update_offering':
                assert isinstance(record, ProviderOffering)
                conn.execute('UPDATE utility_provider_offerings SET active=?,revision=revision+1 WHERE offering_id=?', (record.active, record.offering_id))
            else:
                self._create_utility_plan(conn, record)
            return replace(record, revision=record.revision + 1) if operation.startswith('update') else record

    def _utility_state(self, conn, command):
        from db_household_migration import assert_cutover, is_imported_placeholder
        validate_month(command.effective_month)
        assert_cutover(conn, command.household_id, command.effective_month)
        household, month = command.household_id, command.effective_month
        self._require_household_status(conn, household, archived=False)
        if conn.execute('SELECT 1 FROM household_periods WHERE household_id=? AND month=?', (household, month)).fetchone() and not is_imported_placeholder(conn, household, month):
            raise HouseholdError('Saved month is immutable')
        revision = None
        service_ids = set()
        streams = {source.stream_id for b in command.bindings for source in b.sources}
        if isinstance(command, UtilityAgreementChange):
            service = self._service(conn, household, command.service_id)
            revision = service.revision
            service_ids.add(service.service_id)
            assignments, _ = self._histories(conn, household, service.service_id)
            assignment = resolve_effective(assignments, household, service.service_id, month)
            agreement = conn.execute('SELECT c.service_type_id,g.origin FROM utility_agreements g JOIN utility_connections c USING(connection_id) WHERE g.service_id=? AND g.household_id=?', (service.service_id, household)).fetchone()
            if agreement is None:
                raise HouseholdError('Missing agreement connection')
            type_id, origin = agreement
            streams.update(source.stream_id for b in self._measurement_bindings(conn, household, service.service_id, month) for source in b.sources)
            if any(b.agreement_id != service.service_id for b in command.bindings):
                raise HouseholdError('Foreign measurement agreement')
            if origin == 'legacy' and (command.offering_id is not None or (command.account_id, command.plan_id) != (assignment.account_id, assignment.plan_id)):
                raise HouseholdError('Legacy command permits only source changes')
        else:
            type_id, origin = command.service_type_id, 'explicit'
            _name(command.title)
        if any(b.effective_month != month for b in command.bindings):
            raise HouseholdError('Measurement boundary differs from command')
        if origin == 'explicit':
            tariff = self._utility_plan(conn, command.plan_id)
            selected = conn.execute('''SELECT o.provider_id FROM utility_provider_offerings o
                JOIN utility_service_types t USING(service_type_id)
                JOIN metering_suppliers s ON s.supplier_id=o.provider_id
                WHERE o.offering_id=? AND o.service_type_id=? AND o.active=1 AND t.archived=0''', (command.offering_id, type_id)).fetchone()
            account = conn.execute('''SELECT s.supplier_id FROM household_accounts a
                JOIN metering_supplier_accounts s USING(supplier_account_id)
                JOIN utility_account_metadata m USING(account_id)
                WHERE a.account_id=? AND a.household_id=? AND s.household_id=?
                AND m.household_id=a.household_id AND m.supplier_account_id=a.supplier_account_id
                AND m.provider_id=s.supplier_id''', (command.account_id, household, household)).fetchone()
            if selected is None or account is None or selected[0] != account[0] or tariff.offering_id != command.offering_id:
                raise HouseholdError('Type, offering, plan and personal account disagree')
            plan = tariff
        else:
            plan = self._requirement_plan(conn, command.plan_id)
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('''SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c
            JOIN metering_streams s USING(stream_id) JOIN utility_meter_capabilities m USING(stream_id,channel_id)
            JOIN utility_meter_metadata u USING(stream_id)
            WHERE s.household_id=? AND u.household_id=s.household_id AND c.unit=m.unit''', (household,)))
        assert_measurement_compatible(plan, command.bindings, capabilities)
        for stream in streams:
            assert_household_stream(conn, household, stream)
            service_ids.update(self._source_consumers(conn, household, stream))
        # The source union includes every boundary of all old/proposed consumers.
        plan_ids, account_ids = {command.plan_id}, {command.account_id}
        for identity in service_ids:
            for row in conn.execute('SELECT plan_id,account_id FROM household_assignments WHERE service_id=? AND household_id=?', (identity, household)):
                plan_ids.add(row[0])
                account_ids.add(row[1])
        offerings = {command.offering_id} - {None}
        type_ids, providers, external_accounts = {type_id}, set(), set()
        for identity in plan_ids:
            row = conn.execute('SELECT service_type_id,offering_id FROM utility_plan_metadata WHERE plan_id=?', (identity,)).fetchone()
            if row:
                if row[0] is not None:
                    type_ids.add(row[0])
                if row[1] is not None:
                    offerings.add(row[1])
        for identity in offerings:
            row = conn.execute('SELECT provider_id,service_type_id FROM utility_provider_offerings WHERE offering_id=?', (identity,)).fetchone()
            if row:
                providers.add(row[0])
                type_ids.add(row[1])
        for identity in account_ids:
            row = conn.execute('SELECT supplier_account_id FROM household_accounts WHERE account_id=?', (identity,)).fetchone()
            if row and row[0] is not None:
                external_accounts.add(row[0])
                providers.add(conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?', (row[0],)).fetchone()[0])
        state = [('command', command), self._rows(conn, 'metering_households', 'household_id', {household})]
        for table, key, identities in (
            ('utility_service_types', 'service_type_id', type_ids), ('utility_provider_offerings', 'offering_id', offerings),
            ('metering_suppliers', 'supplier_id', providers), ('metering_supplier_accounts', 'supplier_account_id', external_accounts),
            ('household_accounts', 'account_id', account_ids), ('utility_account_metadata', 'account_id', account_ids),
            ('utility_connections', 'household_id', {household}),
            ('household_periods', 'household_id', {household}),
            ('household_migration_households', 'household_id', {household}),
            ('household_migration_streams', 'household_id', {household}),
        ):
            state.append(self._rows(conn, table, key, identities))
        # Connection population is replay authority even for a source-free creation.
        connections = {r[0] for r in conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?', (household, type_id))}
        state.append(self._rows(conn, 'utility_agreements', 'connection_id', connections))
        for table in ('household_plans', 'household_plan_components', 'household_plan_rates', 'utility_plan_metadata', 'utility_plan_roles'):
            state.append(self._rows(conn, table, 'plan_id', plan_ids))
        for table in ('household_services', 'household_assignments', 'household_activity', 'household_component_bindings', 'utility_agreements', 'utility_assignment_metadata', 'utility_activity_metadata', 'utility_measurement_bindings', 'utility_source_terms'):
            state.append(self._rows(conn, table, 'service_id', service_ids))
        for table in ('metering_streams', 'metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities', 'household_stream_collection'):
            state.append(self._rows(conn, table, 'stream_id', streams))
        state.extend(('snapshot', stream, SQLiteMetering._load(conn, stream)) for stream in sorted(streams))
        return UtilityConfigurationPreparation(command, revision, tuple(state))

    def _translate_utility(self, conn, command):
        row = conn.execute('SELECT p.catalog_service_id,p.provider_id,p.service_type_id,p.offering_id FROM utility_plan_metadata p WHERE p.plan_id=?', (command.plan_id,)).fetchone()
        if row is None or row[0] is None or row[1] is None or row[3] != command.offering_id:
            raise HouseholdError('Explicit catalogue service mapping required')
        if isinstance(command, UtilityAgreementSetup) and row[2] != command.service_type_id:
            raise HouseholdError('Explicit catalogue service mapping required')
        tariff = self._service_tariff_plan(conn, command.plan_id)
        kinds = {c.kind for c in tariff.components}
        method = 'metered' if ChargeKind.METERED in kinds else 'fixed'
        if isinstance(command, UtilityAgreementSetup):
            return ServiceSetup(command.household_id, row[1], command.account_id, method, command.effective_month, row[0], command.title, command.plan_id, bindings=command.bindings)
        service = self._service(conn, command.household_id, command.service_id)
        if service.catalog_service_id is not None and service.catalog_service_id != row[0]:
            raise HouseholdError('Explicit catalogue service mapping required')
        assignments, _ = self._histories(conn, command.household_id, command.service_id)
        assignment = resolve_effective(assignments, command.household_id, command.service_id, command.effective_month)
        return ServiceChange(
            command.household_id, command.service_id, row[1], command.account_id, method,
            command.effective_month, command.plan_id,
            submission_supplier_account_id=assignment.submission_supplier_account_id,
            bindings=command.bindings, catalog_service_id=row[0] if service.catalog_service_id is None else None,
        )

    def prepare_utility(self, command: UtilityAgreementSetup | UtilityAgreementChange) -> UtilityConfigurationPreparation:
        with self.transaction() as conn:
            kinds = {r[0] for r in conn.execute('SELECT charge_kind FROM household_plan_components WHERE plan_id=?', (command.plan_id,))}
            if 'quantity' in kinds:
                raise HouseholdError('Quantity configuration requires replacement')
            mapping = conn.execute('SELECT catalog_service_id,provider_id FROM utility_plan_metadata WHERE plan_id=?', (command.plan_id,)).fetchone()
            if mapping is None or mapping[0] is None:
                if isinstance(command, UtilityAgreementChange) and self._service(conn, command.household_id, command.service_id).catalog_service_id is not None:
                    raise HouseholdError('Canonical service requires canonical configuration')
                expected = self._utility_state(conn, command)
                self._validate_utility_intervals(conn, command)
                return expected
            if mapping[1] is None:
                raise HouseholdError('Explicit provider configuration required')
            canonical = self._service_state(conn, self._translate_utility(conn, command))
            return UtilityConfigurationPreparation(command, canonical.service_revision, (('canonical', canonical),))

    def commit_utility(self, expected: UtilityConfigurationPreparation) -> HouseholdService:
        if not expected.configuration or expected.configuration[0][0] != 'canonical':
            return self._legacy_commit_utility(expected)
        with self.transaction() as conn:
            canonical = self._service_state(conn, self._translate_utility(conn, expected.command))
            if UtilityConfigurationPreparation(expected.command, canonical.service_revision, (('canonical', canonical),)) != expected:
                raise HouseholdConflictError('Utility preparation changed')
        return self._commit_service(canonical, check_gains=False)

    def _legacy_prepare_utility(self, command: UtilityAgreementSetup | UtilityAgreementChange) -> UtilityConfigurationPreparation:
        with self.transaction() as conn:
            expected = self._utility_state(conn, command)
            self._validate_utility_intervals(conn, command)
            return expected

    @staticmethod
    def _binding_semantics(bindings):
        return tuple(sorted((b.component_key, b.role_key, b.operation, tuple(sorted((s.stream_id, s.channel_id, s.unit) for s in b.sources))) for b in bindings))

    def _requirement_plan(self, conn, identity):
        plan = self._plan(conn, identity)
        requirements = {r[0]: r[1] for r in conn.execute('SELECT component_key,measurement_unit FROM household_plan_components WHERE plan_id=?', (identity,))}
        return replace(plan, components=tuple(replace(c, unit=requirements[c.key]) if c.kind is ChargeKind.METERED else c for c in plan.components))

    def _prospective_state(self, conn, command, month, *, proposed):
        """Read-only effective state
        each component retains its own later boundary."""
        household, identity = command.household_id, command.service_id
        assignments, activity = self._histories(conn, household, identity)
        assignment = resolve_effective(assignments, household, identity, month)
        changed_assignment = proposed and not any(command.effective_month < a.effective_month <= month for a in assignments)
        account = command.account_id if changed_assignment else assignment.account_id
        plan_id = command.plan_id if changed_assignment else assignment.plan_id
        plan = self._requirement_plan(conn, plan_id)
        current = {b.component_key: b for b in self._measurement_bindings(conn, household, identity, month)} if not proposed else {}
        bindings = []
        for component in plan.components:
            if component.kind is not ChargeKind.METERED:
                continue
            later = conn.execute('SELECT 1 FROM utility_measurement_bindings WHERE service_id=? AND component_key=? AND effective_month>? AND effective_month<=?', (identity, component.key, command.effective_month, month)).fetchone()
            replacement = next((b for b in command.bindings if b.component_key == component.key), None)
            if proposed and later is None and replacement is not None:
                binding = replacement
            elif proposed:
                # Resolve only this component against the prospective tariff, rather
                # than asking the old tariff to validate a different role set.
                row = conn.execute('SELECT effective_month,role_key,operation FROM utility_measurement_bindings WHERE service_id=? AND component_key=? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (identity, component.key, month)).fetchone()
                if row is None:
                    raise HouseholdError('Incomplete future measurement interval')
                sources = tuple(MeterCapability(*r) for r in conn.execute('SELECT t.stream_id,t.channel_id,c.unit FROM utility_source_terms t JOIN metering_channels c USING(stream_id,channel_id) WHERE t.service_id=? AND t.component_key=? AND t.effective_month=? ORDER BY t.stream_id,t.channel_id', (identity, component.key, row[0])))
                binding = MeasurementBinding(identity, component.key, row[1], row[0], sources, row[2])
            else:
                binding = current[component.key]
            bindings.append(replace(binding, effective_month=month))
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) WHERE s.household_id=?', (household,)))
        assert_measurement_compatible(plan, tuple(bindings), capabilities)
        active = resolve_effective(activity, household, identity, month).active
        return (account, plan_id, active, self._binding_semantics(bindings))

    def _validate_utility_intervals(self, conn, command):
        saved = tuple(self._saved_months(conn, command.household_id, command.effective_month))
        if isinstance(command, UtilityAgreementSetup):
            if saved:
                raise HouseholdError('New agreement affects saved household months')
            return
        events = {command.effective_month, *saved}
        for table in ('household_assignments', 'household_activity', 'utility_measurement_bindings'):
            events.update(r[0] for r in conn.execute(f'SELECT effective_month FROM {table} WHERE household_id=? AND service_id=? AND effective_month>=?', (command.household_id, command.service_id, command.effective_month)))
        for month in sorted(events):
            proposed = self._prospective_state(conn, command, month, proposed=True)
            if month in saved and proposed != self._prospective_state(conn, command, month, proposed=False):
                raise HouseholdError('Configuration change affects saved month')

    def _legacy_commit_utility(self, expected: UtilityConfigurationPreparation) -> HouseholdService:
        with self.transaction(write=True) as conn:
            command = expected.command
            if self._utility_state(conn, command) != expected:
                raise HouseholdConflictError('Utility preparation changed')
            self._validate_utility_intervals(conn, command)
            if isinstance(command, UtilityAgreementSetup):
                return self._configure_utility(conn, command)
            household, identity, month = command.household_id, command.service_id, command.effective_month
            old = self._prospective_state(conn, command, month, proposed=False)
            new = self._prospective_state(conn, command, month, proposed=True)
            if old == new:
                return self._service(conn, household, identity)
            previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
            old_streams = {source.stream_id for b in self._measurement_bindings(conn, household, identity, month) for source in b.sources}
            assignment_changed = old[:2] != new[:2]
            assert expected.service_revision is not None
            revision = expected.service_revision + 1
            if assignment_changed:
                conn.execute('''INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,NULL,?,?)
                    ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,plan_id=excluded.plan_id,submission_supplier_account_id=NULL,revision=excluded.revision''', (household, identity, month, command.account_id, command.plan_id, revision))
                configuration.write_assignment_boundary(conn, household, identity, month, command.offering_id, command.account_id, command.plan_id)
            configuration.write_measurement_boundary(conn, household, identity, month, command.bindings)
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
            conn.execute("UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=? AND origin='explicit'", (revision, household, identity))
            new_streams = {source.stream_id for b in command.bindings for source in b.sources}
            for stream in sorted(old_streams - new_streams):
                if stream_collecting(conn, household, stream, month):
                    continue
                events = self._source_events(conn, household, stream)
                finals = {(date.fromisoformat(event + '-01') - timedelta(days=1)).strftime('%Y-%m') for event in events if event <= month}
                finals.add(previous)
                final = max((m for m in finals if stream_collecting(conn, household, stream, m)), default=None)
                if final is None:
                    continue
                snapshot = SQLiteMetering._load(conn, stream)
                opened = next((e for e in snapshot.episodes if e.closing is None), None)
                if opened is None:
                    continue
                reading = next((r for r in opened.readings if r.month == final), None)
                if reading is not None and {v.channel_id for v in reading.values} == {c.channel_id for c in snapshot.stream.channels}:
                    close_dormant_stream(conn, household, stream, final)
            return self._service(conn, household, identity)

    def workspace_context(self) -> HouseholdContext:
        with self.transaction() as conn:
            row = conn.execute(
                'SELECT s.household_id FROM household_workspace_state s '
                "JOIN metering_households h USING(household_id) "
                "LEFT JOIN household_archive_status a USING(household_id) "
                "WHERE s.singleton=1 AND s.workspace_kind='household' AND a.household_id IS NULL"
            ).fetchone()
            return HouseholdContext('neutral', None, 0) if row is None else HouseholdContext('household', row[0], 0)

    def save_workspace(self, context: HouseholdContext) -> None:
        if context.household_id is None:
            raise HouseholdError('Invalid workspace')
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, context.household_id, archived=False)
            conn.execute('INSERT INTO household_workspace_state(singleton,workspace_kind,household_id) VALUES (1,\'household\',?) ON CONFLICT(singleton) DO UPDATE SET workspace_kind=excluded.workspace_kind,household_id=excluded.household_id', (context.household_id,))

    def list_households(self) -> tuple[Household, ...]:
        with self.transaction() as conn:
            return tuple(Household(*r) for r in conn.execute('SELECT household_id,name,address FROM metering_households ORDER BY name,household_id'))

    def list_household_management(self) -> tuple[HouseholdManagementRow, ...]:
        with self.transaction() as conn:
            rows = conn.execute(
                'SELECT h.household_id,h.name,h.address,a.household_id IS NOT NULL '
                'FROM metering_households h LEFT JOIN household_archive_status a USING(household_id) '
                'ORDER BY h.name,h.household_id'
            )
            return tuple(HouseholdManagementRow(row[0], row[1], row[2], bool(row[3])) for row in rows)

    @staticmethod
    def _require_household_status(conn: sqlite3.Connection, household_id: str, *, archived: bool | None = None) -> None:
        row = conn.execute(
            'SELECT a.household_id IS NOT NULL FROM metering_households h '
            'LEFT JOIN household_archive_status a USING(household_id) WHERE h.household_id=?',
            (household_id,),
        ).fetchone()
        if row is None:
            raise HouseholdError('Оселю не знайдено')
        if archived is not None and bool(row[0]) != archived:
            raise HouseholdConflictError('Стан оселі змінився. Відкрийте форму знову')

    @staticmethod
    def _clear_household_workspace(conn: sqlite3.Connection, household_id: str) -> None:
        conn.execute(
            "DELETE FROM household_workspace_state WHERE household_id=?",
            (household_id,),
        )

    def _assert_archivable(self, conn, household_id):
        month = (self._desktop_clock or date.today)().isoformat()[:7]
        services = tuple(conn.execute(
            'SELECT service_id,title FROM household_services WHERE household_id=? ORDER BY sort_order,service_id',
            (household_id,),
        ))
        for service, title in services:
            current = conn.execute(
                'SELECT active FROM household_activity WHERE household_id=? AND service_id=? '
                'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
                (household_id, service, month),
            ).fetchone()
            future = conn.execute(
                'SELECT 1 FROM household_activity WHERE household_id=? AND service_id=? AND effective_month>? AND active=1',
                (household_id, service, month),
            ).fetchone()
            if (current is not None and current[0]) or future is not None:
                raise HouseholdArchiveError(f'Спочатку припиніть активну або заплановану послугу «{title}»', household_id)
        streams = {stream for service, _ in services for stream in self._subscription_streams(conn, household_id, service)}
        for stream in sorted(streams):
            pending = self.pending_final_reading(conn, SQLiteMetering._load(conn, stream))
            if pending is None:
                continue
            label = conn.execute('SELECT name FROM utility_meter_metadata WHERE stream_id=?', (stream,)).fetchone()
            raise HouseholdArchiveError(
                f'Завершіть облік за {pending.month} для лічильника «{label[0] if label and label[0] else stream}»',
                household_id, final_month=pending.month, actionable_month=pending.month if pending.actionable else None,
                pending=pending,
            )

    def validate_archive_final_reading(self, pending: PendingFinalReading) -> None:
        with self.transaction() as conn:
            self._require_household_status(conn, pending.household_id, archived=False)
            try:
                self._assert_archivable(conn, pending.household_id)
            except HouseholdArchiveError as error:
                if pending.actionable and error.pending == pending:
                    return
            raise HouseholdConflictError('Стан обліку змінився. Відкрийте підтвердження знову')

    def pending_final_reading(
        self, conn: sqlite3.Connection, snapshot: StreamSnapshot, *, include_closed: bool = False,
    ) -> PendingFinalReading | None:
        terminal = pending_terminal_month(conn, snapshot)
        pending = None
        if terminal is not None:
            pending = PendingFinalReading(
                snapshot.stream.household_id, snapshot.stream.stream_id, snapshot.episodes[-1].episode_id,
                snapshot.revision, terminal, self._final_reading_actionable(conn, snapshot, terminal),
            )
        if not include_closed or (pending is not None and pending.actionable):
            return pending
        channels = {channel.channel_id for channel in snapshot.stream.channels}
        for episode in reversed(snapshot.episodes):
            if episode.closing is None or {v.channel_id for v in episode.closing_values or ()} != channels:
                continue
            month = episode.closing.month
            if pending_terminal_month(conn, snapshot, provider_gap_only=True, closed_episode=episode) != month:
                continue
            if self._final_reading_actionable(conn, snapshot, month):
                return PendingFinalReading(
                    snapshot.stream.household_id, snapshot.stream.stream_id, episode.episode_id,
                    snapshot.revision, month, True,
                )
        return pending

    def _final_reading_actionable(self, conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str) -> bool:
        from db_household_migration import assert_cutover, is_imported_placeholder

        household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
        today = (self._desktop_clock or date.today)()
        previous_reporting_month = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
        if month > previous_reporting_month:
            return False
        if (conn.execute('SELECT 1 FROM household_periods WHERE household_id=? AND month=?', (household, month)).fetchone()
                and not is_imported_placeholder(conn, household, month)):
            return False
        try:
            assert_cutover(conn, household, month)
            services = self._period_services(conn, household, month)
            if any(service.assignment.billing_method == 'legacy_quantity'
                   or (service.plan and any(c.kind == ChargeKind.QUANTITY for c in service.plan.components))
                   for service in services):
                return False
            streams = {binding.stream_id for service in services for binding in service.bindings}
            if stream not in streams:
                return False
            installed = set()
            for candidate in streams:
                history = SQLiteMetering._load(conn, candidate)
                if not self._final_stream_saveable(conn, history, month, services):
                    return False
                if period_episodes(history, month):
                    installed.add(candidate)
            for service in services:
                if service.assignment.billing_method == 'monthly_amount':
                    continue
                if service.plan is None:
                    return False
                if any(binding.stream_id not in installed for binding in service.bindings):
                    # Ordinary save records an uncalculated charge when a meter is absent.
                    continue
                identity = service.service.service_id
                components = service.plan.components
                mode = BillingMode.METERED
                if service.service.preset_key is not None and not service.plan.structure_signature.startswith('utility:'):
                    mode = BillingMode(BUILT_IN_PRESETS.get(service.service.preset_key).catalog_mode)
                definition = UtilityDefinition(identity, service.service.title, mode, components=components)
                # Zero quantities verify tariff coverage without choosing readings for the user.
                calculate_utility_period(month, definition, UtilityPeriodInput(identity), metered_quantities=tuple(
                    NamedValue(component.key, Decimal(0)) for component in components if component.kind is ChargeKind.METERED
                ))
            return True
        except (HouseholdError, MeteringStorageError, MeteringError, PeriodCalculationError):
            return False

    @staticmethod
    def _requires_legacy_installation(stream_id: str, services: tuple[ResolvedService, ...]) -> bool:
        return any(
            source.stream_id == stream_id
            for service in services
            if service.service.catalog_service_id is None and service.measurement_bindings is not None
            for binding in service.measurement_bindings
            for source in binding.sources
        )

    @staticmethod
    def _requires_resumption_opening(
        conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, services: tuple[ResolvedService, ...],
    ) -> bool:
        household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
        for service in services:
            if not any(binding.stream_id == stream for binding in service.bindings):
                continue
            consumer = service.service.service_id
            start = None
            for event_month, active in conn.execute(
                'SELECT effective_month,active FROM household_activity WHERE household_id=? AND service_id=? '
                'AND effective_month<=? ORDER BY effective_month DESC', (household, consumer, month),
            ):
                if not active:
                    break
                start = event_month
            else:
                # Initial activity has no preceding inactive state.
                continue
            if start is None:
                continue
            if not SQLiteHouseholds._service_collecting(conn, household, consumer, start):
                continue
            if not any(source.stream_id == stream
                       for binding in SQLiteHouseholds._measurement_bindings(conn, household, consumer, start)
                       for source in binding.sources):
                continue
            if (not stream_collecting(conn, household, stream, _previous_month(start))
                    and not any(start <= episode.opening.month <= month for episode in snapshot.episodes)):
                return True
        return False

    def _final_stream_saveable(
        self, conn: sqlite3.Connection, snapshot: StreamSnapshot, month: str, services: tuple[ResolvedService, ...],
    ) -> bool:
        household, stream = snapshot.stream.household_id, snapshot.stream.stream_id
        previous = _previous_month(month) if month != '0001-01' else None
        episodes = period_episodes(snapshot, month)
        if not episodes:
            if self._requires_legacy_installation(stream, services):
                return False
            return not self._requires_resumption_opening(conn, snapshot, month, services)
        relevant = episodes[-1]
        if (previous is not None and relevant.opening.month < month
                and not stream_collecting(conn, household, stream, previous)):
            return False
        if terminal_month_before_write(conn, snapshot, month, relevant.episode_id):
            return False
        consumption = calculate_monthly_consumption(snapshot.stream, snapshot.episodes, month)
        for missing in consumption.missing_endpoints:
            if (missing.month not in (month, previous)
                    or terminal_month_before_write(conn, snapshot, missing.month, missing.episode_id)
                    or (ended_canonical_stream(conn, stream, missing.month)
                        and not stream_collecting(conn, household, stream, missing.month))):
                return False
            self._assert_monthly_endpoint_mutable(conn, snapshot, missing.episode_id, missing.month)
            SQLiteMetering._mutable_month(conn, stream, missing.month)
        if (snapshot.episodes and snapshot.episodes[-1].closing is None
                and not stream_collecting(conn, household, stream, next_month(month))):
            if relevant.closing is not None:
                return relevant.closing.month == month and snapshot.episodes[-1].opening.month > month
            SQLiteMetering._mutable_month(conn, stream, month)
            SQLiteMetering._boundary(snapshot, month)
        return True

    @staticmethod
    def _period_services(conn: sqlite3.Connection, household_id: str, month: str) -> tuple[ResolvedService, ...]:
        return tuple(
            SQLiteHouseholds._resolve_service(conn, household_id, service_id, month)
            for (service_id,) in conn.execute(
                'SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id',
                (household_id,),
            )
            if SQLiteHouseholds._service_collecting(conn, household_id, service_id, month)
        )

    @staticmethod
    def _assert_monthly_endpoint_mutable(
        conn: sqlite3.Connection, snapshot: StreamSnapshot, episode_id: str, month: str,
        values: tuple[ChannelValue, ...] | None = None,
    ) -> None:
        episode = next((item for item in snapshot.episodes if item.episode_id == episode_id), None)
        additive_episode = None
        if episode is not None:
            existing = next((reading.values for reading in episode.readings if reading.month == month), ())
            channel_ids = {channel.channel_id for channel in snapshot.stream.channels}
            # The shortcut predicts filling missing channels. A write must also preserve every stored value.
            if channel_ids - {value.channel_id for value in existing} and (
                values is None or set(existing).issubset(values)
            ):
                additive_episode = episode_id
        SQLiteHouseholds._assert_stream_mutable(
            conn, snapshot.stream.household_id, snapshot.stream.stream_id, month, additive_episode=additive_episode,
        )

    @staticmethod
    def _assert_stream_mutable(
        conn: sqlite3.Connection, household_id: str, stream_id: str, month: str,
        *, additive_episode: str | None = None,
    ) -> None:
        from db_household_migration import assert_cutover
        assert_cutover(conn, household_id, month)
        for charge_month, raw in conn.execute(
            'SELECT month,payload FROM household_charge_provenance WHERE household_id=? AND month>=?',
            (household_id, month),
        ):
            payload = json.loads(raw)
            if 'source_kind' in payload:
                continue
            for saved in payload.get('streams', ()):
                if saved['stream']['stream_id'] != stream_id:
                    continue
                if (additive_episode is not None and month < charge_month
                        and _frozen_absence_after(saved, charge_month, additive_episode)):
                    continue
                raise HouseholdError('Saved measurement months are immutable')

    def archive_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=False)
            self._assert_archivable(conn, household_id)
            conn.execute('INSERT INTO household_archive_status VALUES (?)', (household_id,))
            self._clear_household_workspace(conn, household_id)

    def restore_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=True)
            conn.execute('DELETE FROM household_archive_status WHERE household_id=?', (household_id,))

    def delete_household(self, household_id: str) -> None:
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id)
            self._clear_household_workspace(conn, household_id)
            conn.execute('DELETE FROM household_archive_status WHERE household_id=?', (household_id,))
            try:
                conn.execute('DELETE FROM metering_households WHERE household_id=?', (household_id,))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
                    raise
                raise HouseholdError('Оселю з пов’язаними даними можна архівувати') from error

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

    def rename_supplier(self, supplier_id: str, expected_name: str, name: str) -> Supplier:
        record = Supplier(supplier_id, _name(name))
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
            configuration.sync_account(conn, record.account_id)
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
            configuration.sync_plan(conn, plan.plan_id, type_id=built_in_service_type_key(preset.key, preset.version))
        return plan

    def copy_plan(self, plan_id: str, name: str, expected_revision: int) -> HouseholdPlan:
        with self.transaction(write=True) as conn:
            old = self._plan(conn, plan_id)
            if old.revision != expected_revision:
                raise HouseholdConflictError('Plan revision changed')
            plan = HouseholdPlan(uuid4().hex, _name(name), old.structure_signature, old.components, old.supplier_id)
            units = {str(r[0]): str(r[1]) for r in conn.execute('SELECT channel_role,measurement_unit FROM household_plan_components WHERE plan_id=? AND channel_role IS NOT NULL', (plan_id,))}
            self._insert_plan(conn, plan, units)
            configuration.sync_plan(conn, plan.plan_id, copy_from=plan_id)
            return plan

    @staticmethod
    def _service(conn: sqlite3.Connection, household_id: str, service_id: str) -> HouseholdService:
        row = conn.execute('SELECT service_id,household_id,preset_key,preset_version,title,sort_order,revision,catalog_service_id FROM household_services WHERE household_id=? AND service_id=?', (household_id, service_id)).fetchone()
        if row is None:
            raise HouseholdError('Unknown or foreign service')
        return HouseholdService(*row)

    def list_services(self, household_id: str) -> tuple[HouseholdService, ...]:
        with self.transaction() as conn:
            return tuple(self._service(conn, household_id, r[0]) for r in conn.execute('SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id', (household_id,)))

    def list_metering_service_configurations(self, household_id: str) -> tuple[HouseholdMeterServiceConfiguration, ...]:
        with self.transaction() as conn:
            result = []
            for row in conn.execute('SELECT service_id FROM household_services WHERE household_id=? ORDER BY sort_order,service_id', (household_id,)):
                service = self._service(conn, household_id, row[0])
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

    @staticmethod
    def _validate_assignment(conn: sqlite3.Connection, service: HouseholdService, account_id: str, plan_id: str, submission: str | None, *, writable: bool = False) -> None:
        plan = SQLiteHouseholds._plan(conn, plan_id)
        if writable and any(c.kind is ChargeKind.QUANTITY for c in plan.components):
            raise HouseholdError('Quantity configuration requires replacement')
        assert_plan_compatible(BUILT_IN_PRESETS.get(cast(str, service.preset_key)), plan)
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
    def _uses_measurement_configuration(conn, household_id, service_id, month):
        raw = conn.execute('SELECT billing_method FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month<=? ORDER BY effective_month DESC LIMIT 1', (household_id, service_id, month)).fetchone()
        return (raw is not None and raw[0] is not None) or conn.execute("SELECT 1 FROM utility_agreements WHERE household_id=? AND service_id=? AND origin='explicit' UNION ALL SELECT 1 FROM utility_measurement_bindings WHERE household_id=? AND service_id=? AND origin='explicit' AND effective_month<=?", (household_id, service_id, household_id, service_id, month)).fetchone() is not None

    @staticmethod
    def _measurement_bindings(conn, household_id, service_id, month):
        """Resolve dated component sources without changing compatibility metadata."""
        validate_month(month)
        service = SQLiteHouseholds._service(conn, household_id, service_id)
        assignments, _ = SQLiteHouseholds._histories(conn, household_id, service_id)
        assignment = resolve_effective(assignments, household_id, service_id, month)
        if assignment.plan_id is None:
            return ()
        plan = SQLiteHouseholds._plan(conn, cast(str, assignment.plan_id))
        if not SQLiteHouseholds._uses_measurement_configuration(conn, household_id, service_id, month):
            bindings = SQLiteHouseholds._bindings(conn, household_id, service_id)
            SQLiteHouseholds._validate_bindings(conn, service, bindings)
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

    _source_consumers = staticmethod(source_consumers)
    _source_events = staticmethod(source_events)

    @staticmethod
    def _validate_bindings(conn: sqlite3.Connection, service: HouseholdService, bindings: tuple[HouseholdComponentBinding, ...]) -> None:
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

    def create_service(self, household_id: str, preset_key: str, title: str, effective_month: str,
                       account_id: str, plan_id: str, *, submission_supplier_account_id: str | None = None,
                       bindings: tuple[tuple[str, str, str], ...] = (), sort_order: int = 0,
                       protect_saved_periods: bool = False) -> HouseholdService:
        validate_month(effective_month)
        preset = BUILT_IN_PRESETS.get(preset_key)
        service = HouseholdService(uuid4().hex, household_id, preset_key, preset.version, _name(title), sort_order)
        records = tuple(HouseholdComponentBinding(household_id, service.service_id, *b) for b in bindings)
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=False)
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            self._validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id, writable=True)
            self._validate_bindings(conn, service, records)
            if protect_saved_periods and next(self._saved_months(conn, household_id, effective_month), None) is not None:
                raise HouseholdError('Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.')
            conn.execute('INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title,sort_order,revision) VALUES (?,?,?,?,?,?,?)', (service.service_id, household_id, preset_key, preset.version, service.title, sort_order, 0))
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,?,?,0)', (household_id, service.service_id, effective_month, account_id, submission_supplier_account_id, plan_id))
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,0)', (household_id, service.service_id, effective_month, 1))
            for b in records:
                conn.execute('INSERT INTO household_component_bindings VALUES (?,?,?,?,?)', (household_id, service.service_id, b.component_key, b.stream_id, b.channel_id))
            configuration.sync_service(conn, household_id, service.service_id)
        return service

    @staticmethod
    def _histories(conn: sqlite3.Connection, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
        assignments = tuple(ServiceAssignment(*r) for r in conn.execute('SELECT household_id,service_id,effective_month,account_id,plan_id,submission_supplier_account_id,revision,billing_method,provider_id FROM household_assignments WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
        projected = []
        for assignment in assignments:
            if assignment.billing_method is None:
                kinds = {r[0] for r in conn.execute('SELECT charge_kind FROM household_plan_components WHERE plan_id=?', (assignment.plan_id,))}
                method = 'legacy_quantity' if 'quantity' in kinds else ('metered' if 'metered' in kinds else 'fixed')
                account = conn.execute('SELECT s.supplier_id FROM household_accounts a LEFT JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.account_id=?', (assignment.account_id,)).fetchone()
                assignment = replace(assignment, billing_method=method, provider_id=assignment.provider_id or (account[0] if account else None))
            projected.append(assignment)
        assignments = tuple(projected)
        activity = tuple(ServiceActivity(r[0], r[1], r[2], bool(r[3]), r[4]) for r in conn.execute('SELECT household_id,service_id,effective_month,active,revision FROM household_activity WHERE household_id=? AND service_id=? ORDER BY effective_month', (household_id, service_id)))
        return assignments, activity

    def histories(self, household_id: str, service_id: str) -> tuple[tuple[ServiceAssignment, ...], tuple[ServiceActivity, ...]]:
        with self.transaction() as conn:
            self._service(conn, household_id, service_id)
            return self._histories(conn, household_id, service_id)

    @staticmethod
    def _resolve_service(conn, household_id, service_id, month):
        """One read-only assembly path for public and caller-owned transactions."""
        validate_month(month)
        service = SQLiteHouseholds._service(conn, household_id, service_id)
        assignments, activity = SQLiteHouseholds._histories(conn, household_id, service_id)
        assignment = resolve_effective(assignments, household_id, service_id, month)
        state = resolve_effective(activity, household_id, service_id, month)
        raw = conn.execute('SELECT billing_method FROM household_assignments WHERE household_id=? AND service_id=? AND effective_month=?', (household_id, service_id, assignment.effective_month)).fetchone()
        if raw is not None and raw[0] is not None:
            plan = SQLiteHouseholds._plan(conn, assignment.plan_id) if assignment.plan_id else None
            if plan is not None:
                ownership = conn.execute('SELECT provider_id,catalog_service_id FROM utility_plan_metadata WHERE plan_id=?', (assignment.plan_id,)).fetchone()
                if ownership is None or tuple(ownership) != (assignment.provider_id, service.catalog_service_id) or plan.supplier_id != assignment.provider_id:
                    raise HouseholdError('Provider, service and tariff ownership disagree')
            account = conn.execute('SELECT s.supplier_id FROM household_accounts a JOIN metering_supplier_accounts s USING(supplier_account_id) WHERE a.household_id=? AND a.account_id=? AND s.household_id=?', (household_id, assignment.account_id, household_id)).fetchone()
            if account is None or account[0] != assignment.provider_id:
                raise HouseholdError('Provider and household account disagree')
            measurement = SQLiteHouseholds._measurement_bindings(conn, household_id, service_id, month)
            bindings = tuple(HouseholdComponentBinding(household_id, service_id, b.component_key, source.stream_id, source.channel_id) for b in measurement for source in b.sources)
            return ResolvedService(service, assignment, state, plan, bindings, measurement)
        plan = SQLiteHouseholds._plan(conn, cast(str, assignment.plan_id))
        explicit = conn.execute("SELECT 1 FROM utility_agreements WHERE household_id=? AND service_id=? AND origin='explicit'", (household_id, service_id)).fetchone() is not None
        dated = SQLiteHouseholds._uses_measurement_configuration(conn, household_id, service_id, month)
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
                SQLiteHouseholds._supplier_account(conn, household_id, assignment.submission_supplier_account_id)
        else:
            SQLiteHouseholds._validate_assignment(conn, service, assignment.account_id, cast(str, assignment.plan_id), assignment.submission_supplier_account_id)
            preset = BUILT_IN_PRESETS.get(cast(str, service.preset_key))
            if service.preset_version != preset.version:
                raise HouseholdError('Unsupported preset identity')
        measurement = SQLiteHouseholds._measurement_bindings(conn, household_id, service_id, month)
        if not dated:
            bindings = SQLiteHouseholds._bindings(conn, household_id, service_id)
            return resolve_service(service, month, assignments, activity, plan, bindings, BUILT_IN_PRESETS.get(cast(str, service.preset_key)))
        bindings = tuple(HouseholdComponentBinding(household_id, service_id, b.component_key, source.stream_id, source.channel_id) for b in measurement for source in b.sources)
        return ResolvedService(service, assignment, state, plan, bindings, measurement)

    def resolve_service(self, household_id: str, service_id: str, month: str) -> ResolvedService:
        with self.transaction() as conn:
            return self._resolve_service(conn, household_id, service_id, month)

    @staticmethod
    def _revision(service: HouseholdService, expected_revision: int) -> None:
        if type(expected_revision) is not int or service.revision != expected_revision:
            raise HouseholdConflictError('Service revision changed')

    @staticmethod
    def _saved_months(
        conn: sqlite3.Connection, household_id: str, month: str, next_event: str | None = None,
    ) -> Iterator[str]:
        from db_household_migration import is_imported_placeholder

        for (saved_month,) in conn.execute(
            'SELECT month FROM household_periods WHERE household_id=? AND month>=? '
            'AND (? IS NULL OR month<?) ORDER BY month',
            (household_id, month, next_event, next_event),
        ):
            if not is_imported_placeholder(conn, household_id, saved_month):
                yield saved_month

    def _assert_reactivation_preserves_saved_periods(
        self, conn: sqlite3.Connection, household_id: str, service_id: str,
        month: str, next_event: str | None,
    ) -> None:
        cutoffs = list_cutoffs(conn)
        for saved_month in self._saved_months(conn, household_id, month, next_event):
            cutoff = assignment_cutoff(conn, household_id, service_id, saved_month, cutoffs)
            if cutoff is None or saved_month < cutoff:
                raise HouseholdError('Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.')

    @staticmethod
    def _saved_affected(conn: sqlite3.Connection, household_id: str, service_id: str, month: str, next_event: str | None) -> bool:
        return conn.execute('SELECT 1 FROM household_charges WHERE household_id=? AND service_id=? AND month>=? AND (? IS NULL OR month<?) LIMIT 1', (household_id, service_id, month, next_event, next_event)).fetchone() is not None

    def assign_service(self, household_id: str, service_id: str, effective_month: str, account_id: str, plan_id: str,
                       *, expected_revision: int, submission_supplier_account_id: str | None = None) -> HouseholdService:
        validate_month(effective_month)
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=False)
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            if service.catalog_service_id is not None:
                raise HouseholdError('Canonical service requires canonical configuration')
            self._validate_assignment(conn, service, account_id, plan_id, submission_supplier_account_id, writable=True)
            assignments, _ = self._histories(conn, household_id, service_id)
            current = resolve_effective(assignments, household_id, service_id, effective_month)
            if (current.account_id, current.plan_id, current.submission_supplier_account_id) == (account_id, plan_id, submission_supplier_account_id):
                return service
            following = min((a.effective_month for a in assignments if a.effective_month > effective_month), default=None)
            if self._saved_affected(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Assignment would change a saved charge')
            revision = service.revision + 1
            conn.execute('INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,submission_supplier_account_id=excluded.submission_supplier_account_id,plan_id=excluded.plan_id,revision=excluded.revision', (household_id, service_id, effective_month, account_id, submission_supplier_account_id, plan_id, revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            configuration.sync_service(conn, household_id, service_id, mutation='assignment', effective_month=effective_month)
            return self._service(conn, household_id, service_id)

    def set_activity(self, household_id: str, service_id: str, effective_month: str, active: bool, *,
                     expected_revision: int, protect_saved_periods: bool = False) -> HouseholdService:
        validate_month(effective_month)
        if type(active) is not bool:
            raise HouseholdError('Activity must be boolean')
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=False)
            from db_household_migration import assert_cutover
            assert_cutover(conn, household_id, effective_month)
            service = self._service(conn, household_id, service_id)
            self._revision(service, expected_revision)
            _, history = self._histories(conn, household_id, service_id)
            current = resolve_effective(history, household_id, service_id, effective_month)
            if active:
                require_assignment_open(conn, household_id, service_id, effective_month)
            if current.active == active:
                return service
            following = min((a.effective_month for a in history if a.effective_month > effective_month), default=None)
            if self._saved_affected(conn, household_id, service_id, effective_month, following):
                raise HouseholdError('Activity would change a saved charge')
            if active and protect_saved_periods:
                self._assert_reactivation_preserves_saved_periods(conn, household_id, service_id, effective_month, following)
            prior_collection = (self._collection_before(conn, household_id, service_id, effective_month)
                                if not active else {})
            earliest = self._earliest_desktop_month() if not active else None
            revision = service.revision + 1
            conn.execute('INSERT INTO household_activity VALUES (?,?,?,?,?) ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET active=excluded.active,revision=excluded.revision', (household_id, service_id, effective_month, int(active), revision))
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household_id, service_id))
            configuration.sync_service(conn, household_id, service_id, mutation='activity', effective_month=effective_month)
            self._finish_collection_change(conn, household_id, prior_collection, earliest)
            return self._service(conn, household_id, service_id)

    def _earliest_desktop_month(self) -> str | None:
        if self._desktop_clock is None:
            return None
        today = self._desktop_clock()
        return (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]

    @staticmethod
    def _subscription_streams(conn, household, service):
        return {row[0] for row in conn.execute(
            'SELECT stream_id FROM household_component_bindings WHERE household_id=? AND service_id=? '
            'UNION SELECT t.stream_id FROM utility_source_terms t WHERE t.service_id=?',
            (household, service, service),
        )}

    def _collection_before(self, conn, household, service, month):
        return self._streams_collection_before(conn, household, self._subscription_streams(conn, household, service), month)

    def _streams_collection_before(self, conn, household, streams, month):
        result = {}
        for stream in sorted(streams):
            snapshot = SQLiteMetering._load(conn, stream)
            if not snapshot.episodes:
                continue
            points = {month, *self._stream_cut_points(conn, household, stream)}
            points.update(episode.opening.month for episode in snapshot.episodes)
            result[stream] = (snapshot, {
                point: stream_collecting(conn, household, stream, point)
                for point in sorted(points) if point >= month
            })
        return result

    def _finish_collection_change(self, conn, household, before, earliest, *, provider_cutoff=False):
        ready = []
        for stream, (snapshot, history) in before.items():
            losses = [month for month, collected in history.items()
                      if collected and not stream_collecting(conn, household, stream, month)]
            for episode in snapshot.episodes:
                last_recorded = max(episode.opening.month, *(r.month for r in episode.readings),
                                    episode.closing.month if episode.closing else episode.opening.month)
                if any(episode.opening.month <= month <= last_recorded for month in losses):
                    raise HouseholdError(f'Change interrupts recorded meter history for {stream}')
                if episode.closing is not None:
                    continue
                for gap in losses:
                    final = _previous_month(gap)
                    if final < episode.opening.month or not stream_collecting(conn, household, stream, final):
                        continue
                    if provider_cutoff:
                        try:
                            SQLiteMetering._mutable_month(conn, stream, final)
                        except MeteringStorageError as error:
                            raise HouseholdError(str(error)) from error
                    if any(not stream_collecting(conn, household, stream, point)
                           for point in self._stream_cut_points(conn, household, stream) | {episode.opening.month}
                           if episode.opening.month <= point < gap):
                        break
                    endpoint = next((r for r in episode.readings if r.month == final), None)
                    if endpoint and {v.channel_id for v in endpoint.values} == {c.channel_id for c in snapshot.stream.channels}:
                        ready.append((stream, final))
                    elif earliest is not None and final < earliest:
                        pending = self.pending_final_reading(conn, snapshot) if provider_cutoff else None
                        if pending is None or pending.month != final or not pending.actionable:
                            raise HouseholdError(f'Cannot submit the final meter period for {stream} in {final}')
                    break
        for stream, final in ready:
            close_dormant_stream(conn, household, stream, final)

    def _stream_cut_points(self, conn, household, stream):
        events = self._source_events(conn, household, stream)
        return {*events, *(_previous_month(event) for event in events if event != '0001-01')}

    @staticmethod
    def _service_collecting(conn, household, service, month):
        activity = conn.execute(
            'SELECT active FROM household_activity WHERE household_id=? AND service_id=? '
            'AND effective_month<=? ORDER BY effective_month DESC LIMIT 1',
            (household, service, month),
        ).fetchone()
        if activity is None or not activity[0]:
            return False
        cutoff = assignment_cutoff(conn, household, service, month)
        return cutoff is None or month < cutoff

    def _active_service_streams(self, conn, household, service, month):
        _, history = self._histories(conn, household, service)
        if not self._service_collecting(conn, household, service, month):
            return set()
        return {source.stream_id for binding in self._measurement_bindings(conn, household, service, month)
                for source in binding.sources}

    def _service_use_before(self, conn, household, service, month, bindings):
        assignments, activity = self._histories(conn, household, service)
        service_points = {month, *(item.effective_month for item in (*assignments, *activity))}
        service_points.update(row[0] for row in conn.execute(
            'SELECT effective_month FROM utility_measurement_bindings WHERE household_id=? AND service_id=?',
            (household, service),
        ))
        candidates = self._subscription_streams(conn, household, service)
        candidates.update(source.stream_id for binding in bindings for source in binding.sources)
        result = {}
        for stream in sorted(candidates):
            snapshot = SQLiteMetering._load(conn, stream)
            points = service_points | self._stream_cut_points(conn, household, stream)
            points.update(e.opening.month for e in snapshot.episodes)
            points.update(next_month(e.closing.month) for e in snapshot.episodes if e.closing is not None)
            result[stream] = (snapshot, {
                point: bool(assignments) and stream in self._active_service_streams(conn, household, service, point)
                for point in sorted(points) if point >= month
            })
        return result

    def _check_gained_streams(self, conn, household, service, before, earliest):
        for stream, (snapshot, uses) in before.items():
            for month, used in uses.items():
                if used or stream not in self._active_service_streams(conn, household, service, month):
                    continue
                snapshot = SQLiteMetering._load(conn, stream)
                if month != '0001-01':
                    previous = _previous_month(month)
                    if stream_collecting(conn, household, stream, previous, include_continuation=False):
                        continue_contiguous_stream(conn, snapshot, previous)
                        snapshot = SQLiteMetering._load(conn, stream)
                if earliest is not None and not self._can_gain_stream(conn, household, snapshot, month, earliest):
                    raise HouseholdError(f'No eligible meter opening for {stream} in {month}; choose another source or month')

    def _can_gain_stream(self, conn, household, snapshot, month, earliest):
        stream = snapshot.stream.stream_id
        collecting_before = stream_collecting(conn, household, stream, _previous_month(month))
        if any(e.opening.month <= month and (e.closing is None or e.closing.month >= month)
               and (e.opening.month == month or collecting_before) for e in snapshot.episodes):
            return True
        if month < earliest or any(e.opening.month > month or (e.closing and e.closing.month > month)
                                   or any(r.month > month for r in e.readings) for e in snapshot.episodes):
            return False
        opened = next((e for e in snapshot.episodes if e.closing is None), None)
        if opened is None:
            return True
        # The existing open episode must end at the first gap after its opening.
        gaps = sorted(point for point in self._stream_cut_points(conn, household, stream) | {month}
                      if opened.opening.month <= point <= month
                      and not stream_collecting(conn, household, stream, point))
        if not gaps:
            return False
        final = _previous_month(gaps[0])
        return final >= max(earliest, opened.opening.month) and stream_collecting(conn, household, stream, final)

    def disconnect_service(self, household_id: str, service_id: str, final_month: str, *, expected_revision: int) -> HouseholdService:
        return self.set_activity(household_id, service_id, next_month(final_month), False, expected_revision=expected_revision)

    def replace_bindings(self, household_id: str, service_id: str, bindings: tuple[HouseholdComponentBinding, ...], *, expected_revision: int) -> HouseholdService:
        with self.transaction(write=True) as conn:
            self._require_household_status(conn, household_id, archived=False)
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
            configuration.sync_service(conn, household_id, service_id, mutation='bindings')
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
            raise HouseholdError('Quantity configuration requires replacement')

@contextmanager
def charge_write_scope(conn: sqlite3.Connection, purpose: str,
                       identities: tuple[tuple[str, str, str], ...]) -> Iterator[None]:
    """Exact accidental-writer guard
    the caller owns transaction/rollback."""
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



def _episode_intersects_month(opening: str, closing: str | None, month: str) -> bool:
    return opening <= month and (closing is None or closing >= month)


def period_episodes(snapshot: StreamSnapshot, month: str) -> tuple[MeterEpisode, ...]:
    return tuple(episode for episode in snapshot.episodes if _episode_intersects_month(
        episode.opening.month, episode.closing.month if episode.closing else None, month,
    ))


def _frozen_absence_after(saved: dict[str, Any], month: str, episode_id: str) -> bool:
    closed_target = False
    seen = set()
    try:
        for episode in saved['episodes']:
            identity = episode['episode_id']
            if not isinstance(identity, str) or not identity or identity in seen:
                return False
            seen.add(identity)
            opening = episode['opening']['month']
            closing = None if episode['closing'] is None else validate_month(episode['closing']['month'])
            validate_month(opening)
            if closing is not None and closing < opening:
                return False
            if _episode_intersects_month(opening, closing, month):
                return False
            if identity == episode_id and closing is not None and closing < month:
                closed_target = True
    except (KeyError, TypeError, HouseholdError):
        return False
    return closed_target


def _previous_month(month: str) -> str:
    return (date.fromisoformat(month + '-01') - timedelta(days=1)).isoformat()[:7]

def stream_collecting(conn: sqlite3.Connection, household_id: str, stream_id: str, month: str,
                      *, include_continuation: bool = True) -> bool:
    validate_month(month)
    migrated = conn.execute('SELECT s.cutover_month FROM household_migration_streams s JOIN household_migration_runs r USING(migration_id) WHERE s.household_id=? AND s.stream_id=? AND r.completed=1', (household_id, stream_id)).fetchone()
    if include_continuation and migrated and migrated[0] != '0001-01' and month == _previous_month(migrated[0]):
        # The imported continuation owns the boundary preceding new activity.
        return True
    for service_id in SQLiteHouseholds._source_consumers(conn, household_id, stream_id):
        if SQLiteHouseholds._service_collecting(conn, household_id, service_id, month):
            if any(source.stream_id == stream_id for b in SQLiteHouseholds._measurement_bindings(conn, household_id, service_id, month) for source in b.sources):
                return True
    return False


def continue_contiguous_stream(conn: sqlite3.Connection, snapshot: StreamSnapshot, previous: str) -> None:
    dormant = conn.execute('SELECT dormant_after_month FROM household_stream_collection WHERE stream_id=?', (snapshot.stream.stream_id,)).fetchone()
    if dormant is None or dormant[0] != previous:
        return
    episode = snapshot.episodes[-1] if snapshot.episodes else None
    if episode is None or episode.closing is None or episode.closing.month != previous:
        return
    if {v.channel_id for v in episode.closing_values or ()} != {c.channel_id for c in snapshot.stream.channels}:
        return
    SQLiteMetering._mutable_month(conn, snapshot.stream.stream_id, previous)
    readings = episode.readings + (MonthlyReading(previous, episode.closing_values or ()),)
    continued = replace(episode, closing=None, closing_values=None, readings=readings)
    candidate = SQLiteMetering._candidate(snapshot, snapshot.episodes[:-1] + (continued,), previous)
    conn.execute("DELETE FROM metering_episode_values WHERE episode_id=? AND kind='closing'", (episode.episode_id,))
    conn.execute('UPDATE metering_episodes SET closing_month=NULL,closing_sequence=NULL WHERE episode_id=?', (episode.episode_id,))
    conn.execute('INSERT INTO metering_reading_months VALUES (?,?)', (episode.episode_id, previous))
    SQLiteMetering._write_values(conn, continued, 'monthly', previous, episode.closing_values or ())
    SQLiteMetering._advance(conn, candidate)
    conn.execute('UPDATE household_stream_collection SET dormant_after_month=NULL,revision=revision+1 WHERE stream_id=?', (snapshot.stream.stream_id,))



def close_dormant_stream(conn: sqlite3.Connection, household_id: str, stream_id: str, final_month: str) -> StreamSnapshot:
    """Shared SQL mechanism for lifecycle and period transaction owners."""
    snapshot = SQLiteMetering._load(conn, stream_id)
    if snapshot.stream.household_id != household_id:
        raise HouseholdError('Foreign stream')
    assert_household_stream(conn, household_id, stream_id)
    if stream_collecting(conn, household_id, stream_id, next_month(final_month)):
        return snapshot
    opened = next((e for e in snapshot.episodes if e.closing is None), None)
    if opened is None:
        return snapshot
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
