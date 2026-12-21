"""Catalogue editing, provider memberships and availability cutoffs."""
import sqlite3
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

from adapters.provider_availability import (
    assignment_cutoff,
    list_cutoffs,
    source_consumers,
    subscription_cutoffs,
)
from adapters.sqlite_metering import SQLiteMetering
from application.catalogue_storage import (
    CatalogServiceCommand,
    CatalogServicePreparation,
    ProviderAvailabilityNotice,
    ProviderCutoffImpact,
    ProviderCutoffPreparation,
    ProviderServiceCommand,
    ProviderServicePreparation,
    UtilityCatalogueCommand,
    UtilityCataloguePreparation,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    next_month,
    validate_month,
)
from core.metering_records import (
    Supplier,
)
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceType,
    TariffPlan,
    effective_provider_cutoff,
)

from .availability import service_collecting
from .collection import (
    finish_collection_change,
    streams_collection_before,
    subscription_streams,
)
from .plans import create_utility_plan
from .records import (
    identity_rows,
    read_service,
    require_household_status,
    required_name,
    retired_provider_interval,
)
from .reporting_month import earliest_desktop_month
from .saved_state import has_saved_charges
from .transactions import HouseholdTransactions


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


def _availability_boundaries(conn, household, service):
    return {r[0] for r in conn.execute("""
        SELECT effective_month FROM household_assignments WHERE household_id=? AND service_id=?
        UNION SELECT effective_month FROM household_activity WHERE household_id=? AND service_id=?
    """, (household, service, household, service))}


def _next_service_event(conn: sqlite3.Connection, table: str, household_id: str, service_id: str, month: str) -> str | None:
    return conn.execute(
        f'SELECT min(effective_month) FROM {table} WHERE household_id=? AND service_id=? AND effective_month>?',
        (household_id, service_id, month),
    ).fetchone()[0]


class CatalogueOperations(HouseholdTransactions):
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
            return _write_catalog_service(conn, expected)

    def save_catalog_service_with_providers(
        self, command: CatalogServiceCommand, existing_provider_ids: tuple[str, ...],
        new_provider_names: tuple[str, ...],
    ) -> CatalogService:
        if command.expected_revision is None and not (existing_provider_ids or new_provider_names):
            raise HouseholdError('Виберіть хоча б одного постачальника')
        new_providers = tuple(Supplier(uuid4().hex, required_name(name)) for name in new_provider_names)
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

            service = _write_catalog_service(conn, expected)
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
        authority: list[object] = [tuple(target), memberships, relevant, earliest_desktop_month(self._desktop_clock)]
        affected_streams = set()
        affected = []
        for home, name, service, title, revision in conn.execute("""
            SELECT DISTINCT h.household_id,h.name,s.service_id,s.title,s.revision
            FROM household_assignments a JOIN household_services s USING(household_id,service_id)
            JOIN metering_households h USING(household_id)
            WHERE a.provider_id=? AND a.billing_method IS NOT NULL
                AND (? IS NULL OR s.catalog_service_id=?) ORDER BY h.household_id,s.service_id
        """, (cutoff.provider_id, cutoff.catalog_service_id, cutoff.catalog_service_id)):
            points = _availability_boundaries(conn, home, service) | {cutoff.cutoff_month}

            def newly_excluded(month):
                after = assignment_cutoff(conn, home, service, month, (*existing, cutoff))
                return (after is not None and month >= after
                        and service_collecting(conn, home, service, month))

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
            affected_streams.update((home, stream) for stream in subscription_streams(conn, home, service))
        for home, stream in sorted(affected_streams):
            consumers = tuple((read_service(conn, home, service), subscription_cutoffs(conn, home, service))
                              for service in source_consumers(conn, home, stream))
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
                streams.update(subscription_streams(conn, affected.household_id, affected.service_id))
            collection = {
                home: streams_collection_before(conn, home, streams, cutoff.cutoff_month)
                for home, streams in by_household.items()
            }
            if cutoff.catalog_service_id is None:
                conn.execute('INSERT INTO utility_provider_cutoffs VALUES (?,?)', (cutoff.provider_id, cutoff.cutoff_month))
            else:
                conn.execute('INSERT INTO utility_provider_service_cutoffs VALUES (?,?,?)',
                             (cutoff.provider_id, cutoff.catalog_service_id, cutoff.cutoff_month))
            earliest = earliest_desktop_month(self._desktop_clock)
            for home, before in collection.items():
                finish_collection_change(conn, home, before, earliest, provider_cutoff=True, desktop_clock=self._desktop_clock)
            return cutoff

    def provider_availability_notices(self, household_id: str) -> tuple[ProviderAvailabilityNotice, ...]:
        from db_household_migration import (
            household_cutover_month,
            is_imported_placeholder,
        )
        horizon = earliest_desktop_month(self._desktop_clock)
        if horizon is None:
            return ()
        with self.transaction() as conn:
            require_household_status(conn, household_id, archived=False)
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
                points = {horizon, *_availability_boundaries(conn, household_id, service)}
                points.update(c.cutoff_month for c in cutoffs)
                points.update(next_month(m) for m in frozen if m != '9999-12')
                by_provider: dict[str, ProviderAvailabilityNotice] = {}
                for month in sorted(points):
                    if month < horizon or retired_provider_interval(conn, household_id, service, month):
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
                        assignment_end = _next_service_event(conn, 'household_assignments', household_id, service, month)
                        if switch is None and not any(m >= month and (assignment_end is None or m < assignment_end) for m in frozen):
                            switch = month
                        activity_end = _next_service_event(conn, 'household_activity', household_id, service, month)
                        if cessation is None and not has_saved_charges(conn, household_id, service, month, activity_end):
                            cessation = month
                    by_provider[provider] = ProviderAvailabilityNotice(
                        household_id, service, revision, title, provider, name, cutoff, switch, cessation,
                    )
                notices.extend(by_provider.values())
            return tuple(notices)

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
        return (("command", command), identity_rows(conn, 'utility_service_types', 'service_type_id', type_ids),
                identity_rows(conn, 'utility_provider_offerings', 'offering_id', offering_ids),
                identity_rows(conn, 'metering_suppliers', 'supplier_id', provider_ids),
                *(identity_rows(conn, t, 'plan_id', plan_ids) for t in ('household_plans', 'household_plan_components', 'household_plan_rates', 'utility_plan_roles', 'utility_plan_metadata')))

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
                create_utility_plan(conn, record)
            return replace(record, revision=record.revision + 1) if operation.startswith('update') else record
