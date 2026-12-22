"""Legacy utility configuration and translation to canonical subscriptions."""
from dataclasses import replace
from datetime import date, timedelta
from uuid import uuid4

import db_utility_configuration as configuration
from adapters.provider_availability import source_consumers, source_events
from adapters.sqlite_metering import SQLiteMetering
from application.household_storage import (
    ServiceChange,
    ServiceSetup,
    UtilityAgreementChange,
    UtilityAgreementSetup,
    UtilityConfigurationPreparation,
)
from core.catalog import (
    ChargeKind,
)
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    MeterCapability,
    assert_measurement_compatible,
    resolve_effective,
    validate_month,
)

from .collection import close_dormant_stream, stream_collecting
from .plans import requirement_plan, service_tariff_plan, utility_plan
from .records import (
    identity_rows,
    read_histories,
    read_service,
    require_household_status,
    required_name,
    retain_displaced_account,
)
from .resolution import (
    binding_semantics,
    effective_installation_sources,
    measurement_bindings,
    reject_removed_meter_sources,
)
from .saved_state import saved_months
from .stream_ownership import assert_household_stream
from .subscription_configuration import commit_subscription, prepare_subscription
from .transactions import HouseholdTransactions


class LegacyConfigurationOperations(HouseholdTransactions):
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
        tariff = utility_plan(conn, setup.plan_id)
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) LEFT JOIN utility_catalogue_meters cm USING(stream_id) WHERE s.household_id=? AND cm.stream_id IS NULL', (setup.household_id,)))
        if any(b.effective_month != setup.effective_month for b in setup.bindings):
            raise HouseholdError('Measurement boundary differs from agreement')
        assert_measurement_compatible(tariff, setup.bindings, capabilities)
        for stream in {source.stream_id for binding in setup.bindings for source in binding.sources}:
            assert_household_stream(conn, setup.household_id, stream)
        connection_id = uuid4().hex
        conn.execute('INSERT OR IGNORE INTO utility_connections VALUES (?,?,?)', (connection_id, setup.household_id, setup.service_type_id))
        connection_id = conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?', (setup.household_id, setup.service_type_id)).fetchone()[0]
        title = required_name(setup.title)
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
        return read_service(conn, setup.household_id, service_id)

    def _utility_state(self, conn, command):
        from db_household_migration import assert_cutover, is_imported_placeholder
        validate_month(command.effective_month)
        assert_cutover(conn, command.household_id, command.effective_month)
        household, month = command.household_id, command.effective_month
        require_household_status(conn, household, archived=False)
        if conn.execute('SELECT 1 FROM household_periods WHERE household_id=? AND month=?', (household, month)).fetchone() and not is_imported_placeholder(conn, household, month):
            raise HouseholdError('Saved month is immutable')
        revision = None
        service_ids = set()
        streams = {source.stream_id for b in command.bindings for source in b.sources}
        if isinstance(command, UtilityAgreementChange):
            service = read_service(conn, household, command.service_id)
            revision = service.revision
            service_ids.add(service.service_id)
            assignments, _ = read_histories(conn, household, service.service_id)
            assignment = resolve_effective(assignments, household, service.service_id, month)
            agreement = conn.execute('SELECT c.service_type_id,g.origin FROM utility_agreements g JOIN utility_connections c USING(connection_id) WHERE g.service_id=? AND g.household_id=?', (service.service_id, household)).fetchone()
            if agreement is None:
                raise HouseholdError('Missing agreement connection')
            type_id, origin = agreement
            streams.update(source.stream_id for b in measurement_bindings(conn, household, service.service_id, month) for source in b.sources)
            if any(b.agreement_id != service.service_id for b in command.bindings):
                raise HouseholdError('Foreign measurement agreement')
            if origin == 'legacy' and (command.offering_id is not None or (command.account_id, command.plan_id) != (assignment.account_id, assignment.plan_id)):
                raise HouseholdError('Legacy command permits only source changes')
        else:
            type_id, origin = command.service_type_id, 'explicit'
            required_name(command.title)
        if any(b.effective_month != month for b in command.bindings):
            raise HouseholdError('Measurement boundary differs from command')
        retained = {(b.component_key, source) for b in measurement_bindings(conn, household, command.service_id, month)
                    for source in b.sources} if isinstance(command, UtilityAgreementChange) else set()
        reject_removed_meter_sources(conn, household, (
            source for b in command.bindings for source in b.sources
            if (b.component_key, source) not in retained
        ))
        if origin == 'explicit':
            tariff = utility_plan(conn, command.plan_id)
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
            plan = requirement_plan(conn, command.plan_id)
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('''SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c
            JOIN metering_streams s USING(stream_id) JOIN utility_meter_capabilities m USING(stream_id,channel_id)
            JOIN utility_meter_metadata u USING(stream_id) LEFT JOIN utility_catalogue_meters cm USING(stream_id)
            WHERE cm.stream_id IS NULL AND s.household_id=? AND u.household_id=s.household_id AND c.unit=m.unit''', (household,)))
        assert_measurement_compatible(plan, command.bindings, capabilities)
        for stream in streams:
            assert_household_stream(conn, household, stream)
            service_ids.update(source_consumers(conn, household, stream))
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
        state = [('command', command), identity_rows(conn, 'metering_households', 'household_id', {household})]
        for table, key, identities in (
            ('utility_service_types', 'service_type_id', type_ids), ('utility_provider_offerings', 'offering_id', offerings),
            ('metering_suppliers', 'supplier_id', providers), ('metering_supplier_accounts', 'supplier_account_id', external_accounts),
            ('household_accounts', 'account_id', account_ids), ('utility_account_metadata', 'account_id', account_ids),
            ('utility_connections', 'household_id', {household}),
            ('household_periods', 'household_id', {household}),
            ('household_migration_households', 'household_id', {household}),
            ('household_migration_streams', 'household_id', {household}),
        ):
            state.append(identity_rows(conn, table, key, identities))
        # Connection population is replay authority even for a source-free creation.
        connections = {r[0] for r in conn.execute('SELECT connection_id FROM utility_connections WHERE household_id=? AND service_type_id=?', (household, type_id))}
        state.append(identity_rows(conn, 'utility_agreements', 'connection_id', connections))
        for table in ('household_plans', 'household_plan_components', 'household_plan_rates', 'utility_plan_metadata', 'utility_plan_roles'):
            state.append(identity_rows(conn, table, 'plan_id', plan_ids))
        for table in ('household_services', 'household_assignments', 'household_activity', 'household_component_bindings', 'utility_agreements', 'utility_assignment_metadata', 'utility_activity_metadata', 'utility_measurement_bindings', 'utility_source_terms'):
            state.append(identity_rows(conn, table, 'service_id', service_ids))
        for table in ('metering_streams', 'metering_channels', 'utility_meter_metadata', 'utility_meter_capabilities', 'household_stream_collection'):
            state.append(identity_rows(conn, table, 'stream_id', streams))
        state.extend(('snapshot', stream, SQLiteMetering._load(conn, stream)) for stream in sorted(streams))
        return UtilityConfigurationPreparation(command, revision, tuple(state))

    def _translate_utility(self, conn, command):
        row = conn.execute('SELECT p.catalog_service_id,p.provider_id,p.service_type_id,p.offering_id FROM utility_plan_metadata p WHERE p.plan_id=?', (command.plan_id,)).fetchone()
        if row is None or row[0] is None or row[1] is None or row[3] != command.offering_id:
            raise HouseholdError('Explicit catalogue service mapping required')
        if isinstance(command, UtilityAgreementSetup) and row[2] != command.service_type_id:
            raise HouseholdError('Explicit catalogue service mapping required')
        tariff = service_tariff_plan(conn, command.plan_id)
        kinds = {c.kind for c in tariff.components}
        method = 'metered' if ChargeKind.METERED in kinds else 'fixed'
        if isinstance(command, UtilityAgreementSetup):
            return ServiceSetup(command.household_id, row[1], command.account_id, method, command.effective_month, row[0], command.title, command.plan_id, bindings=command.bindings)
        service = read_service(conn, command.household_id, command.service_id)
        if service.catalog_service_id is not None and service.catalog_service_id != row[0]:
            raise HouseholdError('Explicit catalogue service mapping required')
        assignments, _ = read_histories(conn, command.household_id, command.service_id)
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
                if isinstance(command, UtilityAgreementChange) and read_service(conn, command.household_id, command.service_id).catalog_service_id is not None:
                    raise HouseholdError('Canonical service requires canonical configuration')
                expected = self._utility_state(conn, command)
                self._validate_utility_intervals(conn, command)
                return expected
            if mapping[1] is None:
                raise HouseholdError('Explicit provider configuration required')
            canonical = prepare_subscription(conn, self._translate_utility(conn, command))
            return UtilityConfigurationPreparation(command, canonical.service_revision, (('canonical', canonical),))

    def commit_utility(self, expected: UtilityConfigurationPreparation) -> HouseholdService:
        if not expected.configuration or expected.configuration[0][0] != 'canonical':
            return self._legacy_commit_utility(expected)
        with self.transaction() as conn:
            canonical = prepare_subscription(conn, self._translate_utility(conn, expected.command))
            if UtilityConfigurationPreparation(expected.command, canonical.service_revision, (('canonical', canonical),)) != expected:
                raise HouseholdConflictError('Utility preparation changed')
        with self.transaction(write=True) as conn:
            return commit_subscription(conn, canonical, check_gains=False, desktop_clock=self._desktop_clock)

    def _legacy_prepare_utility(self, command: UtilityAgreementSetup | UtilityAgreementChange) -> UtilityConfigurationPreparation:
        with self.transaction() as conn:
            expected = self._utility_state(conn, command)
            self._validate_utility_intervals(conn, command)
            return expected

    def _prospective_state(self, conn, command, month, *, proposed):
        """Read-only effective state
        each component retains its own later boundary."""
        household, identity = command.household_id, command.service_id
        assignments, activity = read_histories(conn, household, identity)
        assignment = resolve_effective(assignments, household, identity, month)
        changed_assignment = proposed and not any(command.effective_month < a.effective_month <= month for a in assignments)
        account = command.account_id if changed_assignment else assignment.account_id
        plan_id = command.plan_id if changed_assignment else assignment.plan_id
        if plan_id is None:
            raise HouseholdError('Unknown plan')
        plan = requirement_plan(conn, plan_id)
        current = {b.component_key: b for b in measurement_bindings(conn, household, identity, month)} if not proposed else {}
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
                binding = current.get(component.key)
                if binding is None:
                    continue
            bindings.append(binding)
        if proposed:
            bindings = list(effective_installation_sources(
                conn, household, identity, month, bindings, replaced_month=command.effective_month,
            ))
        bindings = [replace(binding, effective_month=month) for binding in bindings]
        capabilities = tuple(MeterCapability(*r) for r in conn.execute('SELECT c.stream_id,c.channel_id,c.unit FROM metering_channels c JOIN metering_streams s USING(stream_id) LEFT JOIN utility_catalogue_meters cm USING(stream_id) WHERE s.household_id=? AND cm.stream_id IS NULL', (household,)))
        assert_measurement_compatible(plan, tuple(bindings), capabilities, require_all=False)
        active = resolve_effective(activity, household, identity, month).active
        return (account, plan_id, active, binding_semantics(bindings))

    def _validate_utility_intervals(self, conn, command):
        saved = tuple(saved_months(conn, command.household_id, command.effective_month))
        if isinstance(command, UtilityAgreementSetup):
            if saved:
                raise HouseholdError('New agreement affects saved household months')
            return
        events = {command.effective_month, *saved}
        for table in ('household_assignments', 'household_activity', 'utility_measurement_bindings', 'household_manual_meter_bindings'):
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
                return read_service(conn, household, identity)
            previous = (date.fromisoformat(month + '-01') - timedelta(days=1)).strftime('%Y-%m')
            old_streams = {source.stream_id for b in measurement_bindings(conn, household, identity, month) for source in b.sources}
            assignment_changed = old[:2] != new[:2]
            assert expected.service_revision is not None
            revision = expected.service_revision + 1
            if assignment_changed:
                retain_displaced_account(conn, household, identity, month, command.account_id)
                conn.execute('''INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,submission_supplier_account_id,plan_id,revision) VALUES (?,?,?,?,NULL,?,?)
                    ON CONFLICT(household_id,service_id,effective_month) DO UPDATE SET account_id=excluded.account_id,plan_id=excluded.plan_id,submission_supplier_account_id=NULL,revision=excluded.revision''', (household, identity, month, command.account_id, command.plan_id, revision))
                configuration.write_assignment_boundary(conn, household, identity, month, command.offering_id, command.account_id, command.plan_id)
            conn.execute(
                'DELETE FROM household_manual_meter_bindings WHERE household_id=? AND service_id=? AND effective_month=?',
                (household, identity, month),
            )
            configuration.write_measurement_boundary(conn, household, identity, month, command.bindings)
            conn.execute('UPDATE household_services SET revision=? WHERE household_id=? AND service_id=?', (revision, household, identity))
            conn.execute("UPDATE utility_agreements SET revision=? WHERE household_id=? AND service_id=? AND origin='explicit'", (revision, household, identity))
            new_streams = {source.stream_id for b in command.bindings for source in b.sources}
            for stream in sorted(old_streams - new_streams):
                if stream_collecting(conn, household, stream, month):
                    continue
                events = source_events(conn, household, stream)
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
            return read_service(conn, household, identity)
