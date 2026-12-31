"""Desktop facade ownership, restart and command isolation against real adapters."""
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from openpyxl import Workbook

from adapters.sqlite_households import SQLiteHouseholds
from application.catalogue_storage import CatalogServiceCommand
from application.desktop.contract import (
    ActionKey,
    ConflictError,
    DesktopActionCommand,
    StatusTone,
    SubmitBalanceAdjustment,
    SubmitExport,
    SubmitHouseholdFinancial,
    ValidationError,
)
from application.desktop.household_contract import SharedRateEdit
from application.household_storage import (
    HouseholdStreamInput,
    MeterMetadata,
    NewPaymentAccount,
    ServiceChange,
    ServiceSetup,
)
from composition import build_desktop_workflow
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdArchiveError,
    HouseholdConflictError,
    HouseholdError,
    MeasurementBinding,
    MeterCapability,
)
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
)
from core.payments import PaymentAmountChoice
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from core.service_presets import BUILT_IN_PRESETS
from tests.household_records import (
    add_stream,
    adjustments,
    create_stream,
    payments,
    streams,
)
from tests.legacy_services import (
    OfferedService,
    create_offered_plan,
    create_offered_service,
    create_preset_service,
    create_provider_offering,
    create_service_type,
)
from tests.metering_store import MeterStore
from tests.test_household_periods import HouseholdFixture, reporting_day


def history_fixture(case, workflow):
    """Independent synthetic identities for archived, shared-account and Unknown facts."""
    from unittest.mock import patch

    from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
    from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan
    account = case.accounts[case.a].account_id
    provider = case.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?',
        (case.accounts[case.a].supplier_account_id,)).fetchone()[0]
    create_service_type(case.store, ServiceType('history-type', 'Archived history type', 'none'))
    create_provider_offering(case.store, ProviderOffering('history-offer', provider, 'history-type'))
    create_offered_plan(case.store, TariffPlan('history-plan', 'history-offer', 'History fixed',
        (TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, '', None, (TariffRateDefinition('2026-02-01', Decimal('5')),)),), ()))
    case.map_utility_plan('history-plan', provider)
    service = create_offered_service(case.store, OfferedService(case.a, 'history-type', 'history-offer',
        'history-plan', account, '2026-02', 'History agreement', ()))
    case.save(case.a, '2026-02', '115')
    case.conn.execute("UPDATE utility_service_types SET archived=1 WHERE service_type_id='history-type'")
    case.conn.commit()
    unknown = case.store.create_account(case.a, 'Unknown account').account_id
    other = case.store.create_supplier('Other history provider').supplier_id
    personal = case.store.create_supplier_account(case.a, other, 'other')
    case.store.create_account(case.a, 'Other provider account', personal.supplier_account_id)
    for identity, destination, month, amount in (('history-payment', account, '2026-02', '20'),
            ('history-unassigned', account, '2025-12', '7'), ('history-unknown', unknown, '2025-12', '9')):
        form = workflow.financial_form(month, account_id=destination)
        with patch('adapters.household_ledger.uuid4', return_value=Mock(hex=identity)):
            workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(amount), '2026-02-20'))
    return account, service.service_id


class HouseholdDesktopTests(HouseholdFixture):
    def period_fixture_form(self, workflow, month):
        def clock():
            return reporting_day(month)
        with patch.object(workflow.household, '_clock', clock), patch.object(workflow._catalogue, '_desktop_clock', clock):
            return workflow.period_form(month)

    def submit_period_fixture(self, workflow, command):
        def clock():
            return reporting_day(command.period)
        with patch.object(workflow.household, '_clock', clock), patch.object(workflow._catalogue, '_desktop_clock', clock):
            return workflow.submit_period(command)

    def catalogue_service_fixture(self, workflow, method, *, unit='kWh', role_key='energy:1'):
        provider = workflow.create_provider('Catalogue provider').supplier_id
        workflow.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService('catalogue', 'Catalogue service')), (provider,), (),
        )
        if method != 'monthly_amount':
            metered = method == 'metered'
            component = TariffComponentDefinition(
                'charge', 'Charge', ChargeKind.METERED if metered else ChargeKind.FIXED,
                unit if metered else '', role_key if metered else None,
                (TariffRateDefinition('2026-01-01', Decimal('2')),),
            )
            roles = (TariffMeasurementRole(role_key, 'Energy', unit),) if metered else ()
            workflow.create_service_tariff_plan(
                ServiceTariffPlan('catalogue-plan', provider, 'catalogue', 'Catalogue plan', (component,), roles),
            )
        return provider

    def test_number_errors_name_the_visible_field(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        self.save(self.a, '2026-02', '115')
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 4, 21))
        workflow.select_household(self.a)
        service = self.services[self.a].service_id
        reading = workflow.period_form('2026-03')
        group, = reading.groups
        field, = group.fields
        billed = workflow.billed_form('2026-02', service)
        payment = workflow.payment_form('2026-02', service)
        adjustment = workflow.balance_adjustment_form(self.accounts[self.a].account_id)
        for key, label, submit in (
            (field.key, f'{group.title} · {field.label}',
             lambda: workflow.submit_period(reading.submission({field.key: 'abc'}))),
            ('billed.amount', billed.amount.label, lambda: workflow.submit_billed(billed.submission('-1'))),
            ('payment.custom_amount', payment.custom_amount.label,
             lambda: workflow.submit_payment(payment.submission(PaymentAmountChoice.CUSTOM, '1..2'))),
            ('balance_adjustment.amount', 'Сума', lambda: workflow.submit_balance_adjustment(
                SubmitBalanceAdjustment(adjustment.account_key, '2026-02', 'debt', 'NaN', 'x', adjustment.context,
                                        adjustment.financial_state))),
        ):
            with self.subTest(field=key), self.assertRaises(ValidationError) as failure:
                submit()
            self.assertEqual(f'Некоректне числове значення: {label}', str(failure.exception))
            self.assertEqual([key], [problem.field for problem in failure.exception.fields])

    def test_guide_counts_legacy_only_tariffs(self):
        workflow = build_desktop_workflow(self.store.connection_factory)
        workflow.select_household(self.a)
        self.store.create_plan('garbage', 'Legacy guide tariff')
        self.assertEqual((), workflow.list_service_tariff_plans())
        self.assertTrue(workflow.getting_started(workflow.dashboard()).tariffs)

    def test_guide_requires_compatible_installed_meter(self):
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 20))
        provider = self.catalogue_service_fixture(workflow, 'metered')
        _, _, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-02', 'Guide')
        assert stream is not None
        context = workflow.context
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        self.assertTrue(workflow.getting_started(workflow.dashboard()).meters)
        original, = workflow.meter_installations(context)
        workflow.remove_meter_installation(context, original, '2026-02', (Decimal(105),), None)
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(CatalogService('gas', 'Gas')), (provider,), ())
        metadata = MeterMetadata('Газомір', '', (), None)
        workflow.add_meter_installation(context, '2026-02', 'gas', 1, metadata, (Decimal(0),))
        progress = workflow.getting_started(workflow.dashboard())
        self.assertTrue(progress.meters_required)
        self.assertFalse(progress.meters)
        metadata = replace(metadata, name='Сумісний лічильник')
        workflow.add_meter_installation(context, '2026-03', 'catalogue', 1, metadata, (Decimal(0),))
        self.assertTrue(workflow.getting_started(workflow.dashboard()).meters)
        workflow.submit_activity(workflow.activity_form(service, '2026-03', active=False))
        progress = workflow.getting_started(workflow.dashboard())
        self.assertFalse(progress.connections)
        self.assertFalse(progress.meters_required)

    def test_guide_recognizes_retained_catalogue_preset_installations(self):
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 20))
        workflow.select_household(self.a)
        context = workflow.context
        self.install(self.a, 'a')
        supplier = self.plan.supplier_id
        assert supplier is not None
        services = [(self.services[self.a], self.plan)]
        for key in ('gas', 'electricity'):
            preset = BUILT_IN_PRESETS.get(key)
            channels = tuple(MeasurementChannel(c.key, c.key, c.unit) for c in preset.channels)
            create_stream(self.meters, MeasurementStream(key, self.a, channels))
            plan = self.store.create_plan(key, key, supplier)
            service = create_preset_service(self.store,
                self.a, key, key, '2026-01', self.accounts[self.a].account_id, plan.plan_id,
                bindings=tuple((c.key, key, c.channel_key) for c in preset.components if c.channel_key is not None),
            )
            self.meters.commit(self.meters.prepare(self.a, key, 'install'),
                               tuple(ChannelValue(c.channel_id, Decimal(0)) for c in channels))
            services.append((service, plan))
        for service, plan in services:
            self.map_utility_plan(plan.plan_id, supplier)
            self.conn.execute('UPDATE household_services SET catalog_service_id=? WHERE service_id=?',
                              (plan.plan_id + '-catalog', service.service_id))
            self.conn.execute("UPDATE household_assignments SET billing_method='metered', provider_id=? WHERE service_id=?",
                              (supplier, service.service_id))
            self.conn.execute("UPDATE utility_measurement_bindings SET origin='explicit' WHERE service_id=?",
                              (service.service_id,))
            self.conn.commit()
        self.conn.execute('UPDATE utility_meter_metadata SET service_type_id=NULL WHERE household_id=?', (self.a,))
        self.conn.execute('UPDATE household_meter_installations SET resource_type=NULL WHERE household_id=?', (self.a,))
        self.conn.commit()
        from db_utility_configuration import upgrade_catalogue_registers

        with self.store.transaction(write=True) as conn:
            upgrade_catalogue_registers(conn)
        installations = {item.snapshot.stream.stream_id: item for item in workflow.meter_installations(context)}
        self.assertEqual({'a', 'gas', 'electricity'}, installations.keys())
        self.assertTrue(all(item.installed and item.resource_type is None for item in installations.values()))
        progress = workflow.getting_started(workflow.dashboard())
        self.assertTrue(progress.meters_required)
        self.assertTrue(progress.meters)

        create_stream(self.meters, MeasurementStream('unrelated', self.a, (MeasurementChannel('main', 'main', 'м³'),)))
        MeterStore(self.store.connection_factory).install('unrelated', 'unrelated-install', '2026-02', self.values('0'), expected_revision=0)
        workflow.remove_meter_installation(context, installations['gas'], '2026-02', (Decimal(0),), None)
        self.assertFalse(workflow.getting_started(workflow.dashboard()).meters)
        workflow.add_meter_installation(context, '2026-03', services[1][1].plan_id + '-catalog', 1,
                                        MeterMetadata('Replacement', '', (), None), (Decimal(0),))
        self.assertTrue(workflow.getting_started(workflow.dashboard()).meters)

    def test_provider_rename_preserves_identity_and_rejects_stale_edits(self):
        workflow = build_desktop_workflow(self.store.connection_factory)
        provider_id = self.catalogue_service_fixture(workflow, 'fixed')
        duplicate = workflow.create_provider('Catalogue provider')
        account = self.store.create_supplier_account(self.a, provider_id, 'Catalogue account')
        original = next(supplier for supplier in workflow.list_suppliers() if supplier.supplier_id == provider_id)
        memberships = workflow.list_provider_services()
        tariffs = workflow.list_service_tariff_plans()

        renamed = workflow.rename_provider(provider_id, original.name, '  Renamed provider  ')
        self.assertEqual(replace(original, name='Renamed provider'), renamed)
        self.assertEqual(renamed, workflow.rename_provider(provider_id, renamed.name, renamed.name))

        for identity, expected_name in (
            (provider_id, original.name),
            (provider_id, f' {renamed.name} '),
            ('missing', original.name),
        ):
            with self.subTest(identity=identity, expected_name=expected_name):
                with self.assertRaises(HouseholdConflictError):
                    workflow.rename_provider(identity, expected_name, 'Unwanted name')
        with self.assertRaises(HouseholdError):
            workflow.rename_provider(provider_id, renamed.name, '   ')

        self.assertEqual(
            {provider_id: renamed, duplicate.supplier_id: duplicate},
            {supplier.supplier_id: supplier for supplier in workflow.list_suppliers()
             if supplier.supplier_id in (provider_id, duplicate.supplier_id)},
        )
        self.assertEqual(memberships, workflow.list_provider_services())
        self.assertEqual(tariffs, workflow.list_service_tariff_plans())
        self.assertIn(account, self.store.list_supplier_accounts(self.a))

    def catalogue_stream_fixture(self, workflow, context, unit, channel_ids=('main',)):
        snapshot = add_stream(workflow, tuple(
            MeasurementChannel(channel_id, str(number), unit)
            for number, channel_id in enumerate(channel_ids, 1)
        ))
        with self.store.transaction(write=True) as conn:
            conn.execute('INSERT INTO utility_catalogue_meters VALUES (?,?)',
                         (snapshot.stream.stream_id, 'catalogue'))
        return snapshot

    def connect_catalogue_service(self, workflow, provider, method, month, home, *, unit='kWh',
                                  storage=None, submission_provider=None, role_key='energy:1'):
        household = self.store.create_household(home).household_id
        personal = self.store.create_supplier_account(household, provider, home)
        account = self.store.create_account(household, 'Catalogue account', personal.supplier_account_id)
        context = workflow.select_household(household)
        stream_id = None
        bindings = ()
        if method == 'metered':
            snapshot = self.catalogue_stream_fixture(workflow, context, unit)
            stream_id = snapshot.stream.stream_id
            bindings = (MeasurementBinding('new', 'charge', role_key, month,
                                           (MeterCapability(stream_id, 'main', unit),)),)
        submission = (
            self.store.create_supplier_account(household, submission_provider, f'{home} readings').supplier_account_id
            if submission_provider is not None else None
        )
        setup = ServiceSetup(
            household, provider, account.account_id, method, month, 'catalogue',
            submission_supplier_account_id=submission,
            plan_id=None if method == 'monthly_amount' else 'catalogue-plan', bindings=bindings,
        )
        writer = workflow if storage is None else storage
        service = writer.commit_service(writer.prepare_service(setup))
        return household, account.account_id, service.service_id, stream_id

    def change_configuration(self, workflow, household, service, provider, account, month, stream=None):
        bindings = () if stream is None else (MeasurementBinding(
            service, 'charge', 'energy:1', month, (MeterCapability(stream, 'main', 'kWh'),),
        ),)
        command = ServiceChange(household, service, provider, account,
                                'monthly_amount' if stream is None else 'metered', month,
                                None if stream is None else 'catalogue-plan', bindings=bindings)
        return workflow.commit_service(workflow.prepare_service(command))

    def test_service_effective_month_checked_at_prepare_and_submit(self):
        now = [datetime(2026, 3, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        neutral = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        home, account, service, _ = self.connect_catalogue_service(
            workflow, provider, 'monthly_amount', '2026-02', 'Dated service edits',
        )
        command = ServiceChange(home, service, provider, account, 'monthly_amount', '2026-03')
        prepared = workflow.prepare_service(command)
        setup = ServiceSetup(home, provider, account, 'monthly_amount', '2026-03', 'catalogue')
        prepared_setup = workflow.prepare_service(setup)
        activity = workflow.activity_form(service, '2026-03', active=False)
        resume = workflow.resume_form(service, '2026-03')
        before = self.store.histories(home, service), self.store.list_services(home)
        now[0] = datetime(2026, 2, 21)
        for name, call in (
            ('canonical change preparation', lambda: workflow.prepare_service(command)),
            ('retained canonical change', lambda: workflow.commit_service(prepared)),
            ('canonical setup preparation', lambda: workflow.prepare_service(setup)),
            ('retained canonical setup', lambda: workflow.commit_service(prepared_setup)),
            ('activity preparation', lambda: workflow.activity_form(service, '2026-03', active=False)),
            ('retained activity submission', lambda: workflow.submit_activity(activity)),
            ('last active month', lambda: workflow.disconnection_form(service, '2026-02')),
            ('resumption preparation', lambda: workflow.resume_form(service, '2026-03')),
            ('retained resumption submission', lambda: workflow.submit_resume(resume, ())),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(HouseholdError, 'поточний'):
                    call()
                self.assertEqual(before, (self.store.histories(home, service), self.store.list_services(home)))
        workflow.select_household(self.b)
        before_other = self.store.list_services(self.b)
        for selection, desktop, prepare_error, commit_error in (
            ('neutral', neutral, 'Select a household', 'Select a household'),
            ('foreign', workflow, 'Foreign service command', 'Foreign service preparation'),
        ):
            for edit, expected in ((command, prepared), (setup, prepared_setup)):
                with self.subTest(selection=selection, command=type(edit).__name__):
                    with self.assertRaisesRegex(HouseholdError, f'^{prepare_error}$'):
                        desktop.prepare_service(command=edit)
                    with self.assertRaisesRegex(HouseholdError, f'^{commit_error}$'):
                        desktop.commit_service(expected=expected)
                    self.assertEqual(before, (self.store.histories(home, service), self.store.list_services(home)))
                    self.assertEqual(before_other, self.store.list_services(self.b))
        workflow.select_household(home)
        now[0] = datetime(2026, 12, 31)
        with self.assertRaisesRegex(HouseholdError, 'поточний'):
            workflow.disconnection_form(service, '2026-12')
        now[0] = datetime(2027, 1, 1, 0, 30, tzinfo=ZoneInfo('Europe/Kyiv'))
        self.assertEqual('2026-12', now[0].astimezone(timezone.utc).strftime('%Y-%m'))
        form = workflow.disconnection_form(service, '2026-12')
        self.assertEqual('2027-01', form.effective_month)
        workflow.submit_activity(form)
        self.assertTrue(workflow.resolve_service(service, '2026-12').activity.active)
        self.assertFalse(workflow.resolve_service(service, '2027-01').activity.active)

    def test_composed_default_clock_uses_kyiv_month_at_utc_crossover(self):
        instant = datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc)

        def frozen_now(tz=None):
            return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)

        with patch('application.desktop.household_workflow.datetime') as clock_datetime:
            clock_datetime.now.side_effect = frozen_now
            workflow = build_desktop_workflow(self.store.connection_factory)
            provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
            _, _, service, _ = self.connect_catalogue_service(
                workflow, provider, 'monthly_amount', '2026-12', 'Kyiv calendar boundary',
            )
            form = workflow.disconnection_form(service, '2026-12')
            self.assertEqual('2027-01', form.effective_month)
            workflow.submit_activity(form)
            self.assertFalse(workflow.resolve_service(service, '2027-01').activity.active)

    def test_retained_preset_assignment_revalidates_effective_month(self):
        now = [datetime(2026, 3, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        context = workflow.select_household(self.a)
        service = self.services[self.a].service_id
        other = workflow.create_account(context, 'Replacement', self.accounts[self.a].supplier_account_id)
        form = replace(workflow.assignment_form(service, '2026-03'), account_id=other.account_id)
        before = self.store.histories(self.a, service)
        now[0] = datetime(2026, 2, 21)
        with self.assertRaisesRegex(HouseholdError, 'поточний'):
            workflow.assignment_form(service, '2026-03')
        with self.assertRaisesRegex(HouseholdError, 'поточний'):
            workflow.submit_assignment(form)
        self.assertEqual(before, self.store.histories(self.a, service))
        now[0] = datetime(2026, 3, 21)
        workflow.submit_assignment(form)
        self.assertEqual(other.account_id, workflow.resolve_service(service, '2026-03').assignment.account_id)

    def test_saved_empty_period_blocks_interactive_setup_and_reactivation(self):
        from application.desktop.household_workflow import DesktopHouseholdWorkflow

        def now():
            return datetime(2026, 3, 21)

        workflow = build_desktop_workflow(self.store.connection_factory, clock=now)
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        home, _, service, _ = self.connect_catalogue_service(
            workflow, provider, 'monthly_amount', '2026-01', 'Saved empty period',
        )
        workflow.submit_activity(workflow.activity_form(service, '2026-02', active=False))
        saved = self.save(home, '2026-03')
        storage_only = DesktopHouseholdWorkflow(self.store, clock=now)
        storage_only.select_household(home)
        workflow.select_household(home)
        resume = workflow.resume_form(service, '2026-02')
        activity = workflow.activity_form(service, '2026-02', active=True)
        storage_activity = storage_only.activity_form(service, '2026-02', active=True)
        before = self.store.histories(home, service), self.store.list_services(home), streams(workflow)
        for name, call in (
            ('meter resumption', lambda: workflow.submit_resume(resume, ())),
            ('meter activity', lambda: workflow.submit_activity(activity)),
            ('storage activity', lambda: storage_only.submit_activity(storage_activity)),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(HouseholdError, 'збережений'):
                    call()
                self.assertEqual(before, (self.store.histories(home, service), self.store.list_services(home), streams(workflow)))
                self.assertEqual(saved, self.periods.read(home, '2026-03'))

    def test_saved_period_committed_after_resume_preparation_prevents_opening(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        workflow.select_household(self.a)
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        service = self.services[self.a].service_id
        workflow.submit_activity(workflow.activity_form(service, '2026-02', active=False))
        now[0] = datetime(2026, 3, 21)
        resume = workflow.resume_form(service, '2026-03')
        self.assertEqual(('a',), resume.preparation.required_opening_stream_ids)
        saved = self.save(self.a, '2026-03')
        self.assertEqual((), saved.charges)
        before = self.store.histories(self.a, service), streams(workflow)
        with self.assertRaisesRegex(HouseholdError, 'збережений'):
            workflow.submit_resume(resume, (('a', self.values('120')),))
        self.assertEqual(before, (self.store.histories(self.a, service), streams(workflow)))
        self.assertEqual(saved, self.periods.read(self.a, '2026-03'))

    def test_reactivation_keeps_saved_period_excluded_by_activity_or_provider(self):
        from application.desktop.household_workflow import DesktopHouseholdWorkflow

        def now():
            return datetime(2026, 4, 21)

        workflow = build_desktop_workflow(self.store.connection_factory, clock=now)
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        for writer in ('storage-only', 'metering'):
            for boundary in ('activity', 'provider'):
                with self.subTest(writer=writer, boundary=boundary):
                    home, _, service, _ = self.connect_catalogue_service(
                        workflow, provider, 'monthly_amount', '2026-01', f'{writer} {boundary}',
                    )
                    cutoff = None
                    if boundary == 'activity':
                        workflow.submit_activity(workflow.activity_form(service, '2026-04', active=False))
                    else:
                        replacement = workflow.create_provider(f'Scheduled replacement {writer}').supplier_id
                        catalog, = workflow.list_catalog_services()
                        workflow.save_catalog_service_with_providers(
                            CatalogServiceCommand(catalog, catalog.revision), (replacement,), (),
                        )
                        personal = self.store.create_supplier_account(home, replacement, 'Replacement')
                        account = self.store.create_account(home, 'Replacement', personal.supplier_account_id)
                        self.change_configuration(workflow, home, service, replacement, account.account_id, '2026-04')
                        cutoff = ProviderCutoff(replacement, None, '2026-04')
                    workflow.submit_activity(workflow.activity_form(service, '2026-02', active=False))
                    if cutoff is not None:
                        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
                    saved = self.save(home, '2026-04')
                    self.assertEqual((), saved.charges)
                    if writer == 'storage-only':
                        storage_only = DesktopHouseholdWorkflow(self.store, clock=now)
                        storage_only.select_household(home)
                        storage_only.submit_activity(storage_only.activity_form(service, '2026-03', active=True))
                        workflow.select_household(home)
                    else:
                        workflow.submit_resume(workflow.resume_form(service, '2026-03'), ())
                    self.assertEqual([service], [row.service.service_id for row in self.periods.editor(home, '2026-03').services])
                    self.assertEqual((), self.periods.editor(home, '2026-04').services)
                    self.assertEqual(saved, self.periods.read(home, '2026-04'))

    def test_provider_cutoffs_keep_scope_effective_month_and_frozen_bill(self):
        from core.service_catalogue import ProviderOffering, ServiceType, TariffPlan

        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'fixed')
        second = CatalogService('second', 'Second offering')
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(second), (provider,), ())
        home, account, service, _ = self.connect_catalogue_service(workflow, provider, 'fixed', '2026-01', 'Dated home')
        other = workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home, provider, account, 'monthly_amount', '2026-01', 'second',
        )))
        january = self.period_fixture_form(workflow, '2026-01')
        field, = january.groups[0].fields
        self.submit_period_fixture(workflow, january.submission({field.key: '15'}))
        frozen = self.periods.read(home, '2026-01')
        retained = self.periods.editor(home, '2026-02')
        offering = ProviderCutoff(provider, 'catalogue', '2026-02')
        prepared = workflow.prepare_provider_cutoff(offering)
        self.assertEqual([(home, service, '2026-02')], [
            (item.household_id, item.service_id, item.first_affected_month) for item in prepared.affected
        ])
        workflow.enter_household_management()
        self.assertEqual(offering, workflow.commit_provider_cutoff(prepared))
        self.assertEqual([other.service_id], [r.service.service_id for r in self.periods.editor(home, '2026-02').services])
        self.assertEqual(frozen, self.periods.read(home, '2026-01'))
        workflow.select_household(home)
        with self.assertRaises(HouseholdConflictError):
            self.save_period(retained, ())
        with self.assertRaisesRegex(HouseholdError, 'unavailable'):
            workflow.prepare_service(ServiceSetup(home, provider, account, 'monthly_amount', '2026-02', 'catalogue'))
        personal = self.store.create_supplier_account(home, provider, 'Compatibility')
        compatibility_account = self.store.create_account(home, 'Compatibility', personal.supplier_account_id)
        create_service_type(self.store, ServiceType('compatibility', 'Compatibility service', 'none'))
        create_provider_offering(self.store, ProviderOffering('compatibility-offer', provider, 'compatibility'))
        create_offered_plan(self.store, TariffPlan(
            'compatibility-plan', 'compatibility-offer', 'Compatibility tariff',
            (TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, '', None,
                                       (TariffRateDefinition('2026-03-01', Decimal('9')),)),), (),
        ))
        compatible = create_offered_service(self.store, OfferedService(
            home, 'compatibility', 'compatibility-offer', 'compatibility-plan',
            compatibility_account.account_id, '2026-03', 'Compatibility subscription', (),
        ))
        whole = ProviderCutoff(provider, None, '2026-03')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(whole))
        self.assertEqual((whole, offering), workflow.list_provider_cutoffs())
        workflow.select_household(home)
        march = self.period_fixture_form(workflow, '2026-03')
        self.assertEqual([compatible.service_id], [item.service.service_id for item in self.periods.editor(home, '2026-03').services])
        self.submit_period_fixture(workflow, march.submission({}))
        rows = self.conn.execute(
            'SELECT service_id,provider_id,calculated FROM household_charges WHERE household_id=? AND month=?',
            (home, '2026-03'),
        )
        self.assertEqual([(compatible.service_id, provider, Decimal('9'))], [
            (identity, supplier, Decimal(amount)) for identity, supplier, amount in rows
        ])
        self.assertEqual(frozen, self.periods.read(home, '2026-01'))
        self.assertEqual([provider], [item.provider_id for item in workflow.list_available_provider_services('catalogue', '2026-01')])
        self.assertEqual((), workflow.list_available_provider_services('catalogue', '2026-02'))
        self.assertEqual({(service, '2026-02'), (other.service_id, '2026-03')}, {
            (item.service_id, item.cutoff_month) for item in workflow.provider_availability_notices(home)
        })
        workflow.select_household(home)
        payment = workflow.financial_form('2026-01', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(payment, 'payment', Decimal('17'), '2026-02-21'))
        self.assertEqual(Decimal(0), workflow.account_settlement(account).balance)

    def test_cutoff_rechecks_new_affected_home_and_saved_charge(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'fixed')
        cutoff = ProviderCutoff(provider, None, '2026-02')
        empty = workflow.prepare_provider_cutoff(cutoff)
        self.assertEqual((), empty.affected)
        home, _, _, _ = self.connect_catalogue_service(workflow, provider, 'fixed', '2026-02', 'Later home')
        with self.assertRaises(HouseholdConflictError):
            workflow.commit_provider_cutoff(empty)
        prepared = workflow.prepare_provider_cutoff(cutoff)
        february = self.period_fixture_form(workflow, '2026-02')
        self.submit_period_fixture(workflow, february.submission({}))
        saved = self.periods.read(home, '2026-02')
        with self.assertRaisesRegex(HouseholdError, 'saved charge'):
            workflow.commit_provider_cutoff(prepared)
        self.assertEqual((), workflow.list_provider_cutoffs())
        self.assertEqual(saved, self.periods.read(home, '2026-02'))

    def test_cutoff_keeps_reachable_endpoint_and_adjacent_switch_reuses_episode(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, _, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', 'Endpoint home')
        assert stream is not None
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        before, = streams(workflow)
        january = workflow.period_form('2026-01')
        workflow.submit_period(january.submission({f.key: '110' for g in january.groups for f in g.fields}))
        dormant, = streams(workflow)
        self.assertEqual(self.values('110'), dormant.episodes[0].closing_values)
        alternate = workflow.create_provider('Alternate').supplier_id
        catalog, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalog, catalog.revision), (alternate,), ())
        plan, = workflow.list_service_tariff_plans(provider)
        workflow.create_service_tariff_plan(replace(plan, plan_id='alternate-plan', provider_id=alternate))
        external = self.store.create_supplier_account(home, alternate, 'alternate')
        account = self.store.create_account(home, 'Alternate', external.supplier_account_id)
        command = ServiceChange(home, service, alternate, account.account_id, 'metered', '2026-02', 'alternate-plan',
                                bindings=(MeasurementBinding(service, 'charge', 'energy:1', '2026-02',
                                                             (MeterCapability(stream, 'main', 'kWh'),)),))
        workflow.commit_service(workflow.prepare_service(command))
        continued, = streams(workflow)
        self.assertEqual(before.episodes[0].episode_id, continued.episodes[0].episode_id)
        self.assertIsNone(continued.episodes[0].closing)
        self.assertEqual((MonthlyReading('2026-01', self.values('110')),), continued.episodes[0].readings)
        self.assertIsNone(workflow.metering_screen().meters[0].pending_final)

    def test_cutoff_adjacent_switch_reuses_stream_from_another_subscription(self):
        self.assert_adjacent_configuration_gain('switch')

    def test_cutoff_adjacent_same_provider_change_reuses_stream(self):
        self.assert_adjacent_configuration_gain('same-provider')

    def test_cutoff_adjacent_service_setup_reuses_stream(self):
        self.assert_adjacent_configuration_gain('setup')

    def assert_adjacent_configuration_gain(self, mode):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, account, _, stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', f'Adjacent handoff {mode}',
        )
        assert stream is not None
        alternate = workflow.create_provider(f'Alternate {mode}').supplier_id
        catalogue, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalogue, catalogue.revision), (alternate,), ())
        plan, = workflow.list_service_tariff_plans(provider)
        workflow.create_service_tariff_plan(replace(plan, plan_id=f'alternate-{mode}', provider_id=alternate))
        external = self.store.create_supplier_account(home, alternate, 'alternate')
        new_account = self.store.create_account(home, 'Alternate', external.supplier_account_id)
        billed = None
        if mode != 'setup':
            billing_provider, billing_account = ((provider, account) if mode == 'switch'
                                                 else (alternate, new_account.account_id))
            billed = workflow.commit_service(workflow.prepare_service(ServiceSetup(
                home, billing_provider, billing_account, 'monthly_amount', '2026-01', 'catalogue',
            )))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        original, = streams(workflow)
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        january = self.period_fixture_form(workflow, '2026-01')
        self.submit_period_fixture(workflow, january.submission({
            field.key: '50' if billed is not None and field.key == f'{billed.service_id}.billed' else '110'
            for group in january.groups for field in group.fields
        }))
        frozen_january = self.periods.read(home, '2026-01')
        dormant, = streams(workflow)
        self.assertEqual(self.values('110'), dormant.episodes[0].closing_values)

        binding = MeasurementBinding(billed.service_id if billed else 'new', 'charge', 'energy:1', '2026-02',
                                     (MeterCapability(stream, 'main', 'kWh'),))
        if billed is None:
            command = ServiceSetup(
                home, alternate, new_account.account_id, 'metered', '2026-02', 'catalogue',
                plan_id=f'alternate-{mode}', bindings=(binding,),
            )
        else:
            command = ServiceChange(
                home, billed.service_id, alternate, new_account.account_id, 'metered', '2026-02',
                f'alternate-{mode}', bindings=(binding,),
            )
        gained = workflow.commit_service(workflow.prepare_service(command))
        february = self.period_fixture_form(workflow, '2026-02')
        self.submit_period_fixture(workflow, february.submission({
            field.key: '125' for group in february.groups for field in group.fields
        }))
        continued, = streams(workflow)
        episode, = continued.episodes
        self.assertEqual(original.episodes[0].episode_id, episode.episode_id)
        self.assertIsNone(episode.closing)
        self.assertEqual((MonthlyReading('2026-01', self.values('110')),
                          MonthlyReading('2026-02', self.values('125'))), episode.readings)
        self.assertEqual(frozen_january, self.periods.read(home, '2026-01'))
        february_charge, = self.periods.read(home, '2026-02').charges
        self.assertEqual((gained.service_id, Decimal('30')), (february_charge.service_id, february_charge.calculated))

    def test_cutoff_preserves_shared_collection_and_switch_after_gap_requires_opening(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        shared_home, _, shared_service, shared_stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', 'Shared',
        )
        home, _, service, stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', 'Exclusive',
        )
        assert stream is not None and shared_stream is not None
        for household, stream_id in ((shared_home, shared_stream), (home, stream)):
            workflow.select_household(household)
            workflow.submit_meter(workflow.meter_form(stream_id, 'install'), self.values('100'))
        other = workflow.create_provider('Other').supplier_id
        catalog, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalog, catalog.revision), (other,), ())
        plan, = workflow.list_service_tariff_plans(provider)
        workflow.create_service_tariff_plan(replace(plan, plan_id='other', provider_id=other))
        external = self.store.create_supplier_account(shared_home, other, 'other')
        account = self.store.create_account(shared_home, 'Other', external.supplier_account_id)
        workflow.select_household(shared_home)
        workflow.commit_service(workflow.prepare_service(ServiceSetup(
            shared_home, other, account.account_id, 'metered', '2026-01', 'catalogue', plan_id='other',
            bindings=(MeasurementBinding('new', 'charge', 'energy:1', '2026-01',
                                         (MeterCapability(shared_stream, 'main', 'kWh'),)),),
        )))
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        january = workflow.period_form('2026-01')
        workflow.submit_period(january.submission({f.key: '110' for g in january.groups for f in g.fields}))
        shared_snapshot, = streams(workflow)
        self.assertIsNone(shared_snapshot.episodes[0].closing)
        self.assertIsNone(workflow.metering_screen().meters[0].pending_final)
        self.assertEqual(1, len(self.periods.editor(shared_home, '2026-02').services))
        shared_history = self.store.histories(shared_home, shared_service)
        shared_notice, = workflow.provider_availability_notices(shared_home)
        self.assertEqual(
            (shared_home, shared_service, provider, '2026-02'),
            (shared_notice.household_id, shared_notice.service_id,
             shared_notice.provider_id, shared_notice.cutoff_month),
        )

        workflow.select_household(home)
        january = workflow.period_form('2026-01')
        workflow.submit_period(january.submission({f.key: '110' for g in january.groups for f in g.fields}))
        external = self.store.create_supplier_account(home, other, 'other')
        account = self.store.create_account(home, 'Other', external.supplier_account_id)
        command = ServiceChange(home, service, other, account.account_id, 'metered', '2026-03', 'other',
                                bindings=(MeasurementBinding(service, 'charge', 'energy:1', '2026-03',
                                                             (MeterCapability(stream, 'main', 'kWh'),)),))
        now[0] = datetime(2026, 3, 21)
        workflow.commit_service(workflow.prepare_service(command))
        self.assertEqual(other, workflow.resolve_service(service, '2026-03').assignment.provider_id)
        self.assertEqual(shared_history, self.store.histories(shared_home, shared_service))
        self.assertEqual((shared_notice,), workflow.provider_availability_notices(shared_home))
        form = workflow.meter_form(stream, 'install')
        self.assertEqual('2026-03', form.preparation.operation_month)
        workflow.submit_meter(form, self.values('300'))
        snapshot, = streams(workflow)
        self.assertEqual(['2026-01', '2026-03'], [episode.opening.month for episode in snapshot.episodes])

    def test_retrospective_cutoff_accepts_older_saveable_endpoint(self):
        self.retrospective_cutoff(False)

    def test_retrospective_cutoff_completes_partially_saved_terminal_endpoint(self):
        now = [datetime(2026, 1, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        household = self.store.create_household('Partial terminal endpoint').household_id
        personal = self.store.create_supplier_account(household, provider, 'partial')
        account = self.store.create_account(household, 'Catalogue account', personal.supplier_account_id)
        context = workflow.select_household(household)
        tariff, = workflow.list_service_tariff_plans(provider)
        components = tuple(replace(tariff.components[0], key=channel, channel_key=f'energy:{number}')
                           for number, channel in enumerate(('day', 'night'), 1))
        tariff = replace(tariff, plan_id='two-zones', components=components, measurement_roles=tuple(
            TariffMeasurementRole(component.channel_key or '', component.key, 'kWh') for component in components
        ))
        workflow.create_service_tariff_plan(tariff)
        snapshot = self.catalogue_stream_fixture(workflow, context, 'kWh', ('day', 'night'))
        stream = snapshot.stream.stream_id
        bindings = tuple(MeasurementBinding(
            'new', component.key, component.channel_key or '', '2026-01',
            (MeterCapability(stream, component.key, 'kWh'),),
        ) for component in components)
        service = workflow.commit_service(workflow.prepare_service(ServiceSetup(
            household, provider, account.account_id, 'metered', '2026-01', 'catalogue',
            plan_id=tariff.plan_id, bindings=bindings,
        )))
        day = ChannelValue('day', Decimal(0))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), (day, ChannelValue('night', Decimal(100))))
        installed, = streams(workflow)
        episode, = installed.episodes
        self.save_reading(
            stream, episode.episode_id, MonthlyReading('2026-01', (day,)), expected_revision=installed.revision,
        )
        now[0] = datetime(2026, 4, 21)
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        pending = workflow.metering_screen().meters[0].pending_final
        assert pending is not None
        self.assertEqual(('2026-01', True), (pending.month, pending.actionable))

        terminal = workflow.terminal_form(service.service_id, date(2026, 1, 31), resource_stop=False)
        self.assertEqual(((stream, 'night'),), tuple((source, field.channel_id)
                                                   for source, field in terminal.preparation.endpoints))
        workflow.submit_terminal(terminal, (HouseholdStreamInput(
            stream, episode.episode_id, (ChannelValue('night', Decimal(110)),),
        ),))

        closed, = streams(workflow)[0].episodes
        self.assertEqual(episode.episode_id, closed.episode_id)
        self.assertEqual('2026-01', closed.closing.month if closed.closing else None)
        self.assertEqual((day, ChannelValue('night', Decimal(110))), closed.closing_values)
        charge, = self.periods.read(household, '2026-01').charges
        self.assertEqual((service.service_id, Decimal(20)), (charge.service_id, charge.calculated))

    def test_dashboard_reports_ordinary_completion_after_only_terminal_settlement(self):
        now = [datetime(2026, 1, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, _, service, stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', 'Terminal only',
        )
        assert stream is not None
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        now[0] = datetime(2026, 2, 21)
        terminal = workflow.terminal_form(service, date(2026, 1, 31), resource_stop=False)
        (source, endpoint), = terminal.preparation.endpoints
        workflow.submit_terminal(terminal, (HouseholdStreamInput(source, endpoint.episode_id, self.values('110')),))

        editor = self.periods.editor(home, '2026-01')
        self.assertTrue(editor.partial)
        self.assertEqual(((), ()), (editor.services, editor.pending_readings))
        self.assertIn(
            'Усі показники подано. Нарахування виконано.',
            [reminder.message for reminder in workflow.dashboard().reminders],
        )

    def test_retrospective_cutoff_accepts_absent_meter_for_another_service(self):
        self.retrospective_cutoff(True)

    def retrospective_cutoff(self, meter_absent):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, account, service, stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', f'Late cutoff {meter_absent}',
        )
        assert stream is not None
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        if meter_absent:
            context = workflow.select_household(home)
            missing = self.catalogue_stream_fixture(workflow, context, 'kWh')
            other = workflow.commit_service(workflow.prepare_service(ServiceSetup(
                home, provider, account, 'metered', '2026-01', 'catalogue', plan_id='catalogue-plan',
                bindings=(MeasurementBinding('new', 'charge', 'energy:1', '2026-01',
                                             (MeterCapability(missing.stream.stream_id, 'main', 'kWh'),)),),
            )))
        else:
            preset_plan = self.store.create_plan('garbage', 'Preset tariff', provider, {
                'monthly': (TariffRateDefinition('2026-01-01', Decimal('9')),),
            })
            other = create_preset_service(self.store,
                home, 'garbage', 'Billed preset', '2026-01', account, preset_plan.plan_id,
            )
        now[0] = datetime(2026, 4, 21)
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        pending = workflow.metering_screen().meters[0].pending_final
        self.assertIsNotNone(pending)
        assert pending is not None
        self.assertEqual(('2026-01', True), (pending.month, pending.actionable))
        terminal = workflow.terminal_form(service, date(2026, 1, 31), resource_stop=False)
        (source, endpoint), = terminal.preparation.endpoints
        workflow.submit_terminal(terminal, (HouseholdStreamInput(source, endpoint.episode_id, self.values('110')),))
        closing = streams(workflow)[0].episodes[0].closing
        self.assertEqual('2026-01', closing.month if closing else None)
        self.assertNotIn(other.service_id, {charge.service_id for charge in self.periods.read(home, '2026-01').charges})

    def test_scheduled_cutoff_gap_blocks_successor_period_using_prior_episode(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import db
        from adapters.household_periods import HouseholdPeriods
        from core.period_workflow import UtilityPeriodInput

        now = [datetime(2026, 1, 21)]
        database = Path(self.enterContext(TemporaryDirectory())) / 'scheduled-gap.sqlite'
        db.init_db(database=database, now=now[0])
        factory = db.connection_factory(database)
        workflow = build_desktop_workflow(factory, clock=lambda: now[0])
        self.store = SQLiteHouseholds(factory, desktop_clock=lambda: now[0])
        conn = self.enterContext(db.get_connection(database))
        ended = self.catalogue_service_fixture(workflow, 'metered', unit='кВт·год')
        first = workflow.create_provider('Continuing provider').supplier_id
        catalog, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalog, catalog.revision), (first,), ())
        plan, = workflow.list_service_tariff_plans(ended)
        workflow.create_service_tariff_plan(replace(plan, plan_id='first', provider_id=first))
        home, account, service, stream = self.connect_catalogue_service(
            workflow, ended, 'metered', '2026-01', 'Scheduled cutoff', unit='кВт·год',
        )
        assert stream is not None
        personal = self.store.create_supplier_account(home, first, 'First')
        first_account = self.store.create_account(home, 'First', personal.supplier_account_id).account_id
        for month, provider, target_account, plan_id in (
            ('2026-01', first, first_account, 'first'),
            ('2026-04', ended, account, 'catalogue-plan'),
            ('2026-06', first, first_account, 'first'),
        ):
            self.store.commit_service(self.store.prepare_service(ServiceChange(
                home, service, provider, target_account, 'metered', month, plan_id,
                bindings=(MeasurementBinding(service, 'charge', 'energy:1', month,
                                             (MeterCapability(stream, 'main', 'кВт·год'),)),),
            )))
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        cutoff = ProviderCutoff(ended, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        now[0] = datetime(2026, 7, 21)
        meter = MeterStore(factory)
        original = meter.load_stream(stream)
        episode, = original.episodes
        values = self.values('120')
        periods = HouseholdPeriods(self.store)
        june = periods.editor(home, '2026-06')
        before = tuple(conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, '2026-03'):
            periods.save(june, (UtilityPeriodInput(service),), (
                HouseholdStreamInput(stream, episode.episode_id, self.values('130'), '2026-06'),
            ))
        self.assertEqual(before, tuple(conn.iterdump()))
        terminal = workflow.terminal_form(service, date(2026, 3, 31), resource_stop=False)
        workflow.submit_terminal(terminal, (HouseholdStreamInput(stream, episode.episode_id, self.values('110')),))
        closed = meter.load_stream(stream)
        closing = closed.episodes[0].closing
        self.assertEqual('2026-03', closing.month if closing else None)
        opening = workflow.meter_form(stream, 'install')
        self.assertEqual('2026-06', opening.preparation.operation_month)
        workflow.submit_meter(opening, values)
        june = workflow.period_form('2026-06')
        workflow.submit_period(june.submission({f.key: '130' for g in june.groups for f in g.fields}))
        self.assertEqual([service], [r[0] for r in conn.execute('SELECT service_id FROM household_charges WHERE household_id=? AND month=?',
                                                  (home, '2026-06'))])

    def test_physical_replacement_cannot_inherit_system_dormancy(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, _, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', 'Replaced')
        assert stream is not None
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        meter = MeterStore(self.store.connection_factory)
        original = meter.load_stream(stream)
        self.save_reading(stream, original.episodes[0].episode_id,
                          MonthlyReading('2026-01', self.values('110')), expected_revision=original.revision)
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        dormant = meter.load_stream(stream)
        self.assertEqual(self.values('110'), dormant.episodes[0].closing_values)
        replacement = meter.install(stream, 'replacement', '2026-01', self.values('200'),
                                    expected_revision=dormant.revision)
        removed = meter.remove(stream, 'replacement', '2026-01', self.values('205'),
                               expected_revision=replacement.revision)
        other = workflow.create_provider('Other').supplier_id
        catalog, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalog, catalog.revision), (other,), ())
        plan, = workflow.list_service_tariff_plans(provider)
        workflow.create_service_tariff_plan(replace(plan, plan_id='other', provider_id=other))
        external = self.store.create_supplier_account(home, other, 'other')
        account = self.store.create_account(home, 'Other', external.supplier_account_id)
        command = ServiceChange(home, service, other, account.account_id, 'metered', '2026-02', 'other',
                                bindings=(MeasurementBinding(service, 'charge', 'energy:1', '2026-02',
                                                             (MeterCapability(stream, 'main', 'kWh'),)),))
        workflow.commit_service(workflow.prepare_service(command))
        self.assertEqual(removed, meter.load_stream(stream))

    def test_legacy_assignment_before_canonical_repair_keeps_collecting(self):
        workflow = self.build()
        home = self.a
        service = self.services[home]
        self.install(home, 'a')
        provider = self.store.list_suppliers()[0].supplier_id
        account = self.accounts[home].account_id
        workflow.select_household(home)
        catalog = CatalogService('repaired', 'Repaired water')
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalog), (provider,), ())
        command = ServiceChange(home, service.service_id, provider, account, 'monthly_amount', '2026-04',
                                catalog_service_id=catalog.catalog_service_id)
        self.store.commit_service(self.store.prepare_service(command))
        cutoff = ProviderCutoff(provider, catalog.catalog_service_id, '2026-02')
        preview = workflow.prepare_provider_cutoff(cutoff)
        self.assertEqual(['2026-04'], [item.first_affected_month for item in preview.affected])
        workflow.commit_provider_cutoff(preview)
        self.assertEqual([service.service_id], [item.service.service_id
                         for item in self.periods.editor(home, '2026-02').services])
        self.assertEqual((), self.periods.editor(home, '2026-04').services)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 1))
        workflow.select_household(home)
        february = workflow.period_form('2026-02')
        group, = february.groups
        field, = group.fields
        self.assertEqual(('Вода', 'м³'), (field.label, field.unit))
        workflow.submit_period(february.submission({field.key: '110'}))
        reopened = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 3, 1))
        reopened.select_household(home)
        saved_group, = reopened.period_form('2026-02', amend=True).groups
        saved_field, = saved_group.fields
        self.assertEqual(('Основний', 'м³'), (saved_field.label, saved_field.unit))
        saved, = self.periods.read(home, '2026-02').charges
        self.assertIsNone(saved.catalog_service_id)
        self.assertEqual(Decimal('10'), saved.lines[0].quantity)
        self.assertEqual((), self.periods.editor(home, '2026-04').services)
        notice, = workflow.provider_availability_notices(home)
        self.assertEqual(('2026-02', '2026-04'), (notice.cutoff_month, notice.switch_month))

    def test_scheduled_activity_blocks_archive_even_without_installed_meter(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, _, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-03', 'No meter', storage=self.store)
        with self.assertRaises(HouseholdArchiveError):
            workflow.archive_household(workflow.enter_household_management(), home)

        now[0] = datetime(2026, 4, 21)
        workflow.select_household(home)
        ceased = workflow.submit_activity(workflow.activity_form(service, '2026-04', active=False))
        scheduled = self.store.set_activity(home, service, '2026-06', True, expected_revision=ceased.revision)
        with self.assertRaises(HouseholdArchiveError):
            workflow.archive_household(workflow.enter_household_management(), home)
        self.store.set_activity(home, service, '2026-06', False, expected_revision=scheduled.revision)
        facts = self.store.histories(home, service)
        workflow.archive_household(workflow.enter_household_management(), home)
        workflow.restore_household(workflow.context, home)
        workflow.select_household(home)
        self.assertEqual(facts, self.store.histories(home, service))
        snapshot, = streams(workflow)
        self.assertEqual((stream, ()), (snapshot.stream.stream_id, snapshot.episodes))

    def test_archive_pending_endpoint_identifies_exact_late_month(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, account, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', 'Archive home')
        assert stream is not None
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        management = workflow.enter_household_management()
        with self.assertRaises(HouseholdArchiveError):
            workflow.archive_household(management, home)
        workflow.select_household(home)
        cutoff = ProviderCutoff(provider, None, '2026-02')
        workflow.commit_provider_cutoff(workflow.prepare_provider_cutoff(cutoff))
        workflow.submit_activity(workflow.activity_form(service, '2026-02', active=False))
        episode, = MeterStore(self.store.connection_factory).load_stream(stream).episodes
        self.assertIsNone(episode.closing)
        now[0] = datetime(2026, 4, 21)
        management = workflow.enter_household_management()
        with self.assertRaises(HouseholdArchiveError) as failure:
            workflow.archive_household(management, home)
        self.assertEqual((home, '2026-01', '2026-01'),
                         (failure.exception.household_id, failure.exception.final_month, failure.exception.actionable_month))
        pending_final = failure.exception.pending
        assert pending_final is not None
        workflow.validate_archive_final_reading(management, pending_final)
        workflow.select_household(home)
        self.assertEqual(workflow.metering_screen().meters[0].pending_final, pending_final)
        terminal = workflow.terminal_form(service, date(2026, 1, 31), resource_stop=False)
        (source, endpoint), = terminal.preparation.endpoints
        workflow.submit_terminal(terminal, (HouseholdStreamInput(source, endpoint.episode_id, self.values('110')),))
        retained = self.periods.editor(home, '2026-02')
        saved = self.periods.read(home, '2026-01')
        self.assertEqual(-Decimal(20), workflow.account_settlement(account).balance)
        workflow.archive_household(workflow.enter_household_management(), home)
        with self.assertRaises(HouseholdConflictError):
            self.save_period(retained, ())
        self.assertEqual(saved, self.periods.read(home, '2026-01'))

    def assert_lifecycle_rejected(self, workflow, service, operation, message):
        resolved = workflow.service_histories(service)
        measured = streams(workflow)
        facts = self.facts()
        with self.assertRaisesRegex((HouseholdError, ValidationError), message):
            operation()
        self.assertEqual(resolved, workflow.service_histories(service))
        self.assertEqual(measured, streams(workflow))
        self.assertEqual(facts, self.facts())

    def test_dated_change_cannot_split_saved_stream_episode(self):
        provider = self.catalogue_service_fixture(self.build(), 'metered')
        for change in ('provider', 'activity'):
            with self.subTest(change=change):
                now = [datetime(2026, 2, 21)]
                workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
                home, account, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', change)
                assert stream is not None
                workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
                now[0] = datetime(2026, 3, 21)
                if change == 'provider':
                    later = self.store.create_account(home, 'Later account', self.store.create_supplier_account(home, provider, 'later').supplier_account_id)
                    self.change_configuration(workflow, home, service, provider, later.account_id, '2026-03', stream)
                    def operation():
                        return self.change_configuration(workflow, home, service, provider, account, '2026-02')
                else:
                    workflow.commit_service(workflow.prepare_service(ServiceSetup(
                        home, provider, account, 'metered', '2026-03', 'catalogue',
                        plan_id='catalogue-plan', bindings=(MeasurementBinding(
                            'new', 'charge', 'energy:1', '2026-03', (MeterCapability(stream, 'main', 'kWh'),),
                        ),),
                    )))
                    # Preserve a later inactive boundary so March has no saved charge for the edited service.
                    workflow.submit_activity(workflow.activity_form(service, '2026-03', active=False))
                    def operation():
                        return workflow.submit_activity(workflow.activity_form(service, '2026-02', active=False))
                form = self.period_fixture_form(workflow, '2026-03')
                fields = {field.key: '120' if '2026-03' in field.key else '110'
                          for group in form.groups for field in group.fields}
                self.submit_period_fixture(workflow, form.submission(fields))
                saved = self.periods.read(home, '2026-03')
                self.assertEqual(['2026-03'],
                                 [r.month for r in streams(workflow)[0].episodes[0].readings])
                self.assert_lifecycle_rejected(workflow, service, operation, 'recorded meter history')
                self.assertEqual(saved, self.periods.read(home, '2026-03'))

    def test_cessation_preserves_opening_and_reachable_final_month(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        for cutoff, today, message in (
            ('2026-01', datetime(2026, 2, 21), 'recorded meter history'),
            ('2026-03', datetime(2026, 5, 21), 'final meter period'),
            ('2026-03', datetime(2026, 3, 21), None),
        ):
            with self.subTest(cutoff=cutoff, today=today):
                now[0] = datetime(2026, 2, 21)
                home, _, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', 'Continuity')
                assert stream is not None
                workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
                storage = SQLiteHouseholds(self.store.connection_factory, desktop_clock=lambda: now[0])
                revision = workflow.resolve_service(service, '2026-06').service.revision
                ceased = storage.set_activity(home, service, '2026-06', False,
                                              expected_revision=revision)
                self.meters.resume(ceased.household_id, service, '2026-06', (), expected_revision=ceased.revision)
                now[0] = today
                form = workflow.activity_form(service, cutoff, active=False)
                if message:
                    self.assert_lifecycle_rejected(workflow, service, lambda: workflow.submit_activity(form), message)
                    continue
                workflow.submit_activity(form)
                period = workflow.period_form('2026-02')
                workflow.submit_period(period.submission({f.key: '115' for g in period.groups for f in g.fields}))
                closing = streams(workflow)[0].episodes[0].closing
                assert closing is not None
                self.assertEqual('2026-02', closing.month)
                self.assertFalse(workflow.resolve_service(service, '2026-03').activity.active)
                self.assertTrue(workflow.resolve_service(service, '2026-06').activity.active)

    def test_meter_preparation_after_former_consumer_switches_to_monthly_amount(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, account, service, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', 'Shared meter')
        assert stream is not None
        workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home, provider, account, 'metered', '2026-01', 'catalogue', plan_id='catalogue-plan',
            bindings=(MeasurementBinding('new', 'charge', 'energy:1', '2026-01', (MeterCapability(stream, 'main', 'kWh'),)),),
        )))
        self.change_configuration(workflow, home, service, provider, account, '2026-02')
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        self.assertEqual(self.values('100'), streams(workflow)[0].episodes[0].opening_values)

    def test_gained_stream_needs_usable_episode_or_ordinary_installation(self):
        now = [datetime(2026, 2, 21)]
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        provider = self.catalogue_service_fixture(workflow, 'metered')
        for case, month in (('retrospective', '2026-02'), ('unreachable', '2026-04'),
                            ('later opening', '2026-04'), ('reachable', '2026-06'),
                            ('inactive at edit', '2026-02')):
            with self.subTest(case=case):
                now[0] = datetime(2026, 2, 21)
                home, account, owner, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-01', case)
                assert stream is not None
                target = workflow.commit_service(workflow.prepare_service(ServiceSetup(
                    home, provider, account, 'monthly_amount', '2026-01', 'catalogue',
                ))).service_id
                if case not in ('retrospective', 'inactive at edit'):
                    workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
                    now[0] = datetime(2026, 3, 21)
                    workflow.submit_activity(workflow.activity_form(owner, '2026-03', active=False))
                if case == 'inactive at edit':
                    workflow.submit_activity(workflow.activity_form(target, '2026-02', active=False))
                    now[0] = datetime(2026, 3, 21)
                    workflow.submit_resume(workflow.resume_form(target, '2026-03'), ())
                if case == 'later opening':
                    form = workflow.period_form('2026-02')
                    workflow.submit_period(form.submission({
                        f.key: '110' if '.main' in f.key else '20' for g in form.groups for f in g.fields
                    }))
                    now[0] = datetime(2026, 5, 21)
                    workflow.submit_resume(workflow.resume_form(owner, '2026-05'), ((stream, self.values('300')),))
                if case == 'reachable':
                    storage = SQLiteHouseholds(self.store.connection_factory, desktop_clock=lambda: now[0])
                    self.change_configuration(storage, home, target, provider, account, month, stream)
                    self.assertEqual('metered', workflow.resolve_service(target, month).assignment.billing_method)
                else:
                    now[0] = datetime(2026, 5, 21)
                    self.assert_lifecycle_rejected(workflow, target, lambda: self.change_configuration(
                        workflow, home, target, provider, account, month, stream,
                    ), 'meter opening')

    def dated_provider_handoff_fixture(self, now):
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        role_key = 'energy:1'
        old = self.catalogue_service_fixture(workflow, 'metered', role_key=role_key)
        new = workflow.create_provider('New provider').supplier_id
        catalogue, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalogue, catalogue.revision), (old, new), ())
        home, old_account, retiring, stream = self.connect_catalogue_service(
            workflow, old, 'metered', '2026-02', 'Handoff household', role_key=role_key,
        )
        assert stream is not None
        role = TariffMeasurementRole(role_key, 'Energy', 'kWh')
        workflow.create_service_tariff_plan(ServiceTariffPlan(
            'successor-plan', new, 'catalogue', 'Successor tariff',
            (TariffComponentDefinition('charge', 'Charge', ChargeKind.METERED, 'kWh', role_key,
                                       (TariffRateDefinition('2026-02-15', Decimal('3')),)),), (role,),
        ))
        personal = self.store.create_supplier_account(home, new, 'New account')
        account = self.store.create_account(home, 'New account', personal.supplier_account_id)
        source = MeterCapability(stream, 'main', 'kWh')
        shared = workflow.commit_service(workflow.prepare_service(ServiceSetup(
            home, old, old_account, 'metered', '2026-02', 'catalogue', title='Shared service',
            plan_id='catalogue-plan', bindings=(MeasurementBinding('new', 'charge', role_key, '2026-02', (source,)),),
        )))
        MeterStore(self.store.connection_factory).install(stream, 'handoff-episode', '2026-02', self.values('100'), expected_revision=0)
        command = ServiceChange(
            home, retiring, new, account.account_id, 'metered', '2026-02', 'successor-plan',
            bindings=(MeasurementBinding(retiring, 'charge', role_key, '2026-02', (source,)),),
            installation_context=workflow.context, switch_date=date(2026, 2, 15),
        )
        return workflow, command, old_account, shared.service_id, stream

    def test_dated_provider_handoff_preserves_independent_month_end_and_correction(self):
        now = [date(2026, 2, 15)]
        workflow, command, old_account, shared, stream = self.dated_provider_handoff_fixture(now)
        home, retiring = command.household_id, command.service_id
        unrelated = self.meters.add_meter_installation(
            home, '2026-02', 'catalogue', 1, MeterMetadata('Unbound', '', ('',), None), (Decimal(0),),
        )
        self.meters.remove_meter_installation(home, unrelated, '2026-02', (Decimal(1),), None)
        prepared = workflow.prepare_service(command)
        assert prepared.handoff is not None
        self.assertTrue(prepared.handoff.actionable)
        submission = (HouseholdStreamInput(stream, 'handoff-episode', self.values('150')),)
        with self.assertRaises(HouseholdError):
            workflow.commit_service(prepared)
        self.assertEqual((), self.periods.list_periods(home))
        successor = workflow.commit_service(prepared, readings=submission)
        with self.assertRaises(HouseholdError):
            workflow.commit_service(prepared, readings=submission)
        charge, = self.periods.read(home, '2026-02').charges
        self.assertEqual((retiring, Decimal('50'), old_account), (charge.service_id, charge.lines[0].quantity, charge.account_id))
        self.assertTrue(workflow.period_form('2026-02').unavailable_reason)
        now[0] = date(2026, 3, 1)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        form = workflow.period_form('2026-02')
        workflow.submit_period(form.submission({field.key: '180' for group in form.groups for field in group.fields}))
        charges = {item.service_id: item for item in self.periods.read(home, '2026-02').charges}
        self.assertEqual({retiring: Decimal('50'), successor.service_id: Decimal('30'), shared: Decimal('80')},
                         {identity: item.lines[0].quantity for identity, item in charges.items()})
        self.assertEqual(command.account_id, charges[successor.service_id].account_id)
        self.assertEqual(Decimal('-260.00'), workflow.account_settlement(old_account).balance)
        self.assertEqual(Decimal('-90.00'), workflow.account_settlement(command.account_id).balance)
        report = workflow.quick_report('2026-02')
        self.assertCountEqual(['150', '180', '180'], [card.items[0].text for card in report.cards])
        workbook = workflow.build_export(workflow.export_form().submission('2026-02', '2026-02')).workbook
        assert isinstance(workbook, Workbook)
        self.assertEqual(350, workbook['Періоди']['B5'].value)
        self.assertCountEqual([(150, 100), (180, 150), (180, 100)], [
            values for values in workbook['Показники'].iter_rows(min_row=5, min_col=6, max_col=7, values_only=True)
        ])
        amendment = workflow.period_form('2026-02', amend=True)
        editable = {field.key: '185' for group in amendment.groups for field in group.fields if field.editable}
        workflow.submit_period(amendment.submission(editable))
        charges = {item.service_id: item for item in self.periods.read(home, '2026-02').charges}
        self.assertEqual({retiring: Decimal('50'), successor.service_id: Decimal('35'), shared: Decimal('85')},
                         {identity: item.lines[0].quantity for identity, item in charges.items()})

    def test_scheduled_handoff_survives_restart_and_skipped_reporting_month(self):
        now = [date(2026, 2, 10)]
        workflow, command, _, shared, stream = self.dated_provider_handoff_fixture(now)
        home, retiring = command.household_id, command.service_id
        prepared = workflow.prepare_service(command)
        assert prepared.handoff is not None
        self.assertFalse(prepared.handoff.actionable)
        successor = workflow.commit_service(prepared)
        self.assertEqual((), self.periods.list_periods(home))

        now[0] = date(2026, 4, 1)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now[0])
        blocked = self.periods.editor(home, '2026-03')
        self.assertEqual(((stream, '2026-02'),), blocked.terminal_blockers)
        form = workflow.terminal_form(retiring, date(2026, 2, 15), resource_stop=False)
        workflow.submit_terminal(form, (HouseholdStreamInput(stream, 'handoff-episode', self.values('150')),))
        march = workflow.period_form('2026-03')
        workflow.submit_period(march.submission({field.key: '200' for group in march.groups for field in group.fields}))
        charges = {item.service_id: item for item in self.periods.read(home, '2026-03').charges}
        self.assertEqual({successor.service_id: Decimal('50'), shared: Decimal('100')},
                         {identity: item.lines[0].quantity for identity, item in charges.items()})
        february, = self.periods.read(home, '2026-02').charges
        self.assertEqual((retiring, Decimal('50')), (february.service_id, february.lines[0].quantity))

    def test_replacement_after_dated_handoff_bills_only_successor_contribution(self):
        self.check_replacement_after_provider_handoff(pending=False)

    def test_replacement_after_pending_handoff_keeps_retiring_chronology(self):
        self.check_replacement_after_provider_handoff(pending=True)

    def test_replacement_on_pending_handoff_date_uses_physical_final_once(self):
        self.check_replacement_after_provider_handoff(pending=True, same_day=True)

    def check_replacement_after_provider_handoff(self, *, pending, same_day=False):
        now = [date(2026, 2, 10 if pending else 15)]
        workflow, command, _, shared, stream = self.dated_provider_handoff_fixture(now)
        home, retiring = command.household_id, command.service_id
        readings = (HouseholdStreamInput(stream, 'handoff-episode', self.values('150')),)
        successor = workflow.commit_service(workflow.prepare_service(command), readings=() if pending else readings)
        now[0] = date(2026, 2, 15 if same_day else 20)
        physical_final = Decimal('150' if same_day else '160')
        old = next(item for item in workflow.meter_installations(workflow.context) if item.snapshot.stream.stream_id == stream)
        workflow.remove_meter_installation(workflow.context, old, '2026-02', (physical_final,), now[0])
        replacement = workflow.add_meter_installation(
            workflow.context, '2026-02', 'catalogue', 1, MeterMetadata('Replacement', '', (), now[0]),
            (Decimal('10'),),
        )
        replacement_source = MeterCapability(replacement.snapshot.stream.stream_id, '1', 'kWh')
        for identity in (successor.service_id, shared):
            binding = workflow.meter_binding_form(workflow.context, identity, '2026-02')
            workflow.submit_meter_bindings(binding, (replace(binding.bindings[0], sources=(replacement_source,)),))
        if pending:
            handoff = workflow.terminal_form(retiring, date(2026, 2, 15), resource_stop=False)
            with self.assertRaises(HouseholdError):
                workflow.submit_terminal(handoff, (HouseholdStreamInput(stream, 'handoff-episode', self.values('170')),))
            self.assertEqual((), self.periods.list_periods(home))
            workflow.submit_terminal(handoff, () if same_day else readings)
        now[0] = date(2026, 3, 1)
        form = workflow.period_form('2026-02')
        workflow.submit_period(form.submission({field.key: '35' for group in form.groups for field in group.fields}))
        charges = {item.service_id: item for item in self.periods.read(home, '2026-02').charges}
        self.assertEqual({retiring: Decimal('50'), successor.service_id: Decimal('25' if same_day else '35'),
                          shared: Decimal('75' if same_day else '85')},
                         {identity: item.lines[0].quantity for identity, item in charges.items()})

    def test_provider_switch_bills_new_account_and_keeps_frozen_old_charge_payable(self):
        workflow = self.build()
        old = self.catalogue_service_fixture(workflow, 'fixed')
        new = workflow.create_provider('New provider').supplier_id
        catalogue, = workflow.list_catalog_services()
        workflow.save_catalog_service_with_providers(CatalogServiceCommand(catalogue, catalogue.revision), (old, new), ())
        other_home, other_account, other_service, _ = self.connect_catalogue_service(
            workflow, old, 'fixed', '2026-01', 'Other household',
        )
        january = self.period_fixture_form(workflow, '2026-01')
        self.submit_period_fixture(workflow, january.submission({}))
        home, old_account, service, _ = self.connect_catalogue_service(
            workflow, old, 'fixed', '2026-01', 'Moving household',
        )
        january = self.period_fixture_form(workflow, '2026-01')
        self.submit_period_fixture(workflow, january.submission({}))
        historic = self.periods.read(home, '2026-01')
        new_personal = self.store.create_supplier_account(home, new, 'NEW')
        new_account = self.store.create_account(home, 'New settlement', new_personal.supplier_account_id).account_id
        later_external = self.store.create_supplier_account(home, old, 'LATER')
        later_account = self.store.create_account(home, 'Later settlement', later_external.supplier_account_id).account_id
        later = ServiceChange(home, service, old, later_account, 'fixed', '2026-04', 'catalogue-plan')
        self.store.commit_service(self.store.prepare_service(later))
        old_personal, = (personal for personal in self.store.list_supplier_accounts(home)
                         if personal.account_number == 'Moving household')
        foreign_personal, = self.store.list_supplier_accounts(other_home)
        switch = ServiceChange(
            home, service, new, new_account, 'monthly_amount', '2026-02',
            submission_supplier_account_id=old_personal.supplier_account_id,
        )
        for invalid, message in (
            (replace(switch, submission_supplier_account_id=foreign_personal.supplier_account_id),
             'Unknown or foreign supplier account'),
            (replace(switch, submission_supplier_account_id='unknown'), 'Unknown or foreign supplier account'),
            (replace(switch, account_id=old_account), 'Provider and household account disagree'),
            (replace(switch, billing_method='fixed', plan_id='catalogue-plan'), 'tariff ownership disagree'),
        ):
            with self.subTest(command=invalid):
                with self.assertRaisesRegex(HouseholdError, message):
                    workflow.prepare_service(invalid)
        workflow.commit_service(workflow.prepare_service(switch))
        assignment = workflow.resolve_service(service, '2026-02').assignment
        self.assertEqual((new_account, old_personal.supplier_account_id),
                         (assignment.account_id, assignment.submission_supplier_account_id))
        february = self.period_fixture_form(workflow, '2026-02')
        field, = february.groups[0].fields
        self.submit_period_fixture(workflow, february.submission({field.key: '31.25'}))
        charge, = self.periods.read(home, '2026-02').charges
        self.assertEqual((service, new_account, None, 'NEW', Decimal('31.25')), (
            charge.service_id, charge.account_id, charge.plan_id, charge.payment_account_text, charge.billed,
        ))
        self.assertEqual(historic, self.periods.read(home, '2026-01'))
        self.assertEqual((old, new, old), tuple(workflow.resolve_service(service, month).assignment.provider_id
                                               for month in ('2026-01', '2026-02', '2026-04')))
        self.assertEqual(later_account, workflow.resolve_service(service, '2026-04').assignment.account_id)
        self.assert_lifecycle_rejected(workflow, service, lambda: workflow.submit_activity(
            workflow.activity_form(service, '2026-02', active=False),
        ), 'saved charge')
        financial = workflow.financial_form('2026-01', account_id=old_account)
        workflow.submit_financial(SubmitHouseholdFinancial(financial, 'payment', Decimal('2'), '2026-02-21'))
        self.assertEqual(Decimal('0'), workflow.account_settlement(old_account).balance)
        self.assertEqual(-Decimal('31.25'), workflow.account_settlement(new_account).balance)
        workflow.select_household(other_home)
        self.assertEqual(old, workflow.resolve_service(other_service, '2026-02').assignment.provider_id)
        self.assertEqual(-Decimal('2'), workflow.account_settlement(other_account).balance)

    def test_reading_progress_wording(self):
        from application.desktop.read_workflow import _reading_progress

        self.install(self.a, 'a')
        for stream in ('cold', 'hot'):
            create_stream(self.meters, MeasurementStream(stream, self.a, (MeasurementChannel('main', 'main', 'м³'),)))
            self.add_service(self.a, stream, stream)
            self.add_service(self.a, stream, f'Shared {stream}')
            self.install(self.a, stream)
        workflow = self.build()
        workflow.select_household(self.a)
        workflow.submit_period(workflow.period_form().submission({'stream.a.2026-01.main': '110'}))
        self.assertEqual('Нараховано за 1 із 5 послуг. Залишилося подати 2 показники.',
                         workflow.dashboard().reminders[0].message)
        for count, noun in ((11, 'показників'), (14, 'показників'), (21, 'показник'), (22, 'показники')):
            with self.subTest(count=count):
                self.assertTrue(_reading_progress(1, 25, count).endswith(f'{count} {noun}.'))

    def test_early_readings_continue_through_partial_entry_and_rollover(self):
        now = datetime(2026, 1, 31)
        self.store._desktop_clock = lambda: now
        home = self.store.create_household('Early household').household_id
        water_provider = self.store.create_supplier('Water provider').supplier_id
        external = self.store.create_supplier_account(home, water_provider, 'water')
        water_account = self.store.create_account(home, 'Water', external.supplier_account_id)
        water_rates = {key: (TariffRateDefinition('2026-01-01', Decimal(1)),)
                       for key in ('supply', 'drainage', 'subscription')}
        water_plan = self.store.create_plan('water', 'Water', water_provider, water_rates)
        create_stream(self.meters, MeasurementStream('water', home, (MeasurementChannel('main', 'main', 'м³'),)))
        create_preset_service(self.store, home, 'water', 'Water', '2026-01', water_account.account_id,
                              water_plan.plan_id, bindings=(('supply', 'water', 'main'), ('drainage', 'water', 'main')))
        self.install(home, 'water')
        provider = self.store.create_supplier('Electricity provider').supplier_id
        external = self.store.create_supplier_account(home, provider, 'electricity')
        account = self.store.create_account(home, 'Electricity', external.supplier_account_id)
        rates = {zone: (TariffRateDefinition('2026-01-01', Decimal(1)),) for zone in ('day', 'night')}
        plan = self.store.create_plan('electricity', 'Electricity', provider, rates)
        stream = 'electricity'
        zones = tuple(MeasurementChannel(zone, zone, 'кВт·год') for zone in rates)
        create_stream(self.meters, MeasurementStream(stream, home, zones))
        electricity = create_preset_service(
            self.store, home, 'electricity', 'Electricity', '2026-01', account.account_id,
            plan.plan_id, bindings=tuple((zone, stream, zone) for zone in rates),
        )
        self.meters.commit(self.meters.prepare(home, stream, 'install'), tuple(
            ChannelValue(zone, Decimal(0)) for zone in rates
        ))
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now)
        workflow.select_household(home)
        offset = workflow.reporting_offset_form(provider)
        workflow.submit_reporting_offset(offset, '-1')

        def fields(form):
            return {field.key: field for group in form.groups for field in group.fields}

        day, night = (f'stream.electricity.2026-01.{zone}' for zone in ('day', 'night'))
        water = 'stream.water.2026-01.main'
        start = workflow.period_form()
        self.assertEqual('2026-01', start.period)
        self.assertEqual('Доступно з 01.02.2026', fields(start)[water].lock_reason)
        self.assertTrue(fields(start)[day].editable)
        dashboard = workflow.dashboard()
        self.assertFalse(dashboard.cards)
        self.assertEqual('Подання показників за січень 2026', dashboard.reminders[0].title)
        self.assertIn('Залишилося подати 3 показники.', dashboard.reminders[0].message)
        with self.assertRaises(ValidationError):
            workflow.submit_period(start.submission({water: '110'}))
        self.assertEqual(
            'Частину даних місяця збережено',
            workflow.submit_period(start.submission({day: '0', night: '', water: ''})).notice,
        )
        self.assertIn(
            'Нараховано за 0 із 2 послуг. Залишилося подати 2 показники.',
            workflow.dashboard().reminders[0].message,
        )
        with self.assertRaises(ConflictError):
            workflow.submit_period(start.submission({night: '5'}))

        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now)
        append = workflow.period_form()
        self.assertNotIn(day, fields(append))
        amendment = workflow.period_form(amend=True)
        saved, = fields(amendment).values()
        self.assertEqual(Decimal(0), saved.initial)
        self.assertTrue(saved.editable)
        workflow.submit_period(amendment.submission({saved.key: '1'}))
        append = workflow.period_form()
        offset = workflow.reporting_offset_form(provider)
        workflow.submit_reporting_offset(offset, None)
        with self.assertRaises(ConflictError):
            workflow.submit_period(append.submission({night: '0'}))
        locked = workflow.period_form()
        self.assertEqual('2026-01', locked.period)
        self.assertFalse(fields(locked)[night].editable)
        self.assertIn(
            '. Подання даних доступне з 01.02.2026.', workflow.dashboard().reminders[0].message,
        )
        offset = workflow.reporting_offset_form(provider)
        workflow.submit_reporting_offset(offset, '-1')
        append = workflow.period_form()
        workflow.submit_period(append.submission({night: '0'}))
        dashboard = workflow.dashboard()
        self.assertEqual('2026-01', dashboard.period)
        self.assertEqual([electricity.service_id], [card.service_key for card in dashboard.cards])
        self.assertEqual(
            'Нараховано за 1 із 2 послуг. Залишилося подати 1 показник.',
            dashboard.reminders[0].message,
        )

        now = datetime(2026, 2, 1)
        append = workflow.period_form()
        self.assertTrue(fields(append)[water].editable)
        self.assertEqual(
            'Місяць збережено повністю',
            workflow.submit_period(append.submission({water: '110'})).notice,
        )
        self.assertEqual('Усі показники подано. Нарахування виконано.', workflow.dashboard().reminders[0].message)
        now = datetime(2026, 2, 28)
        closed = workflow.period_form('2026-01', amend=True)
        self.assertTrue(fields(closed))
        self.assertFalse(any(field.editable for field in fields(closed).values()))
        self.assertIn('закритий', closed.unavailable_reason or '')
        dashboard = workflow.dashboard()
        self.assertEqual('2026-01', dashboard.period)
        self.assertEqual('Подання показників за лютий 2026', dashboard.reminders[0].title)

    def test_catalogue_metered_periods_share_tariff_with_independent_sources_and_accounts(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        submitter = workflow.create_provider('Readings company').supplier_id
        for home, opening, endpoint, amount, submission_provider in (
            ('Catalogue A', '100', '111', '22', submitter),
            ('Catalogue B', '200', '219', '38', None),
        ):
            household, account, service, stream = self.connect_catalogue_service(
                workflow, provider, 'metered', '2026-01', home, submission_provider=submission_provider,
            )
            reading_text = f'{home} readings' if submission_provider is not None else None
            submission_id = next(
                (personal.supplier_account_id for personal in self.store.list_supplier_accounts(household)
                 if personal.account_number == reading_text),
                None,
            )
            assignment = self.store.resolve_service(household, service, '2026-01').assignment
            self.assertEqual((account, submission_id), (assignment.account_id, assignment.submission_supplier_account_id))
            assert stream is not None
            workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values(opening))
            form = workflow.period_form()
            group, = form.groups
            field, = group.fields
            self.assertEqual(service, group.service_key)
            self.assertEqual(f'stream.{stream}.2026-01.main', field.key)
            workflow.submit_period(form.submission({field.key: endpoint}))
            charge, = self.periods.read(household, '2026-01').charges
            self.assertEqual((service, 'catalogue-plan', account, home, Decimal(amount)),
                             (charge.service_id, charge.plan_id, charge.account_id,
                              charge.payment_account_text, charge.calculated))
            meter, = streams(workflow)
            self.assertEqual((stream, self.values(endpoint)),
                             (meter.stream.stream_id, meter.episodes[0].readings[0].values))
            self.assertEqual(-Decimal(amount), workflow.account_settlement(account).balance)
            if submission_provider is not None:
                same_company = self.store.create_supplier_account(household, provider, 'New readings')
                boundary = ServiceChange(
                    household, service, provider, account, 'metered', '2026-02', 'catalogue-plan',
                    submission_supplier_account_id=same_company.supplier_account_id,
                    bindings=(MeasurementBinding(service, 'charge', 'energy:1', '2026-02',
                                                 (MeterCapability(stream, 'main', 'kWh'),)),),
                )
                workflow.commit_service(workflow.prepare_service(boundary))
                february = self.store.resolve_service(household, service, '2026-02').assignment
                self.assertEqual(same_company.supplier_account_id, february.submission_supplier_account_id)
                workflow.commit_service(workflow.prepare_service(replace(boundary, submission_supplier_account_id=None)))
                self.assertIsNone(self.store.resolve_service(household, service, '2026-02').assignment.submission_supplier_account_id)
            saved, = self.periods.read(household, '2026-01').charges
            self.assertEqual((home, reading_text), (saved.payment_account_text, saved.submission_account_text))
            details, = workflow.details('2026-01').utilities
            self.assertIn(f'Платіжний особовий рахунок: {home}', details.account_text or '')
            report, = workflow.quick_report('2026-01').cards
            expected_items = (reading_text, endpoint) if reading_text is not None else (endpoint,)
            self.assertEqual(expected_items, tuple(item.text for item in report.items))

    def test_catalogue_period_keeps_tariff_order_and_saved_captions(self):
        self.check_catalogue_period_captions(migrated=False)

    def test_migrated_catalogue_period_uses_tariff_captions_and_ordinal_mapping(self):
        self.check_catalogue_period_captions(migrated=True)

    def check_catalogue_period_captions(self, *, migrated):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        household, account, service, _ = self.connect_catalogue_service(
            workflow, provider, 'monthly_amount', '2026-01', 'Three registers',
        )
        group_key = 'meter' if migrated else 'group'
        plan_zones = ((1, 'Off peak'), (2, 'Standard')) if migrated else ((3, 'Peak'), (1, 'Off peak'), (2, 'Standard'))
        components_with_rates = (('b', 2, 3), ('c', 1, 2), ('d', 1, 7))
        if not migrated:
            components_with_rates = (('a', 3, 5), *components_with_rates)
        roles = tuple(TariffMeasurementRole(f'{group_key}:{number}', title, 'custom')
                      for number, title in plan_zones)
        components = tuple(TariffComponentDefinition(
            key, key, ChargeKind.METERED, 'custom', f'{group_key}:{number}',
            (TariffRateDefinition('2026-01-01', Decimal(rate)),),
        ) for key, number, rate in components_with_rates)
        workflow.create_service_tariff_plan(ServiceTariffPlan(
            'three', provider, 'catalogue', 'Three zones', components, roles,
        ))
        openings = (Decimal(1), Decimal(10)) if migrated else (Decimal(1), Decimal(10), Decimal(100))
        meter = workflow.add_meter_installation(
            workflow.context, '2026-01', 'catalogue', len(openings),
            MeterMetadata('Named meter', '', (), None), openings,
        )
        stream_id = meter.snapshot.stream.stream_id
        change = ServiceChange(household, service, provider, account, 'metered', '2026-01', 'three',
                               bindings=tuple(MeasurementBinding(
                                   service, component.key, component.channel_key, '2026-01',
                                   (MeterCapability(stream_id, component.channel_key[-1], 'custom'),),
                               ) for component in components if component.channel_key is not None))
        workflow.commit_service(workflow.prepare_service(change))
        if migrated:
            from db_households import initialize

            with self.conn:
                self.conn.execute('DROP TABLE utility_catalogue_meters')
                for old, ordinal in (('night', '1'), ('day', '2')):
                    role = f'meter:{ordinal}'
                    self.conn.execute(
                        "UPDATE metering_channels SET role=?,unit='physical' WHERE stream_id=? AND role=?",
                        (old, stream_id, ordinal),
                    )
                    self.conn.execute("UPDATE utility_plan_roles SET role_key=? WHERE plan_id='three' AND role_key=?",
                                      (old, role))
                    self.conn.execute(
                        "UPDATE household_plan_components SET channel_role=?,unit='' WHERE plan_id='three' AND channel_role=?",
                        (old, role),
                    )
                    self.conn.execute('UPDATE utility_measurement_bindings SET role_key=? WHERE service_id=? AND role_key=?',
                                      (old, service, role))
            initialize(self.conn)
        form = workflow.period_form()
        group, = form.groups
        captions = (('Off peak', 'custom'), ('Standard', 'custom'))
        raw_readings = ('3', '14')
        quantities = {'b': Decimal(4), 'c': Decimal(2), 'd': Decimal(2)}
        if not migrated:
            captions = (*captions, ('Peak', 'custom'))
            raw_readings = (*raw_readings, '108')
            quantities['a'] = Decimal(8)
        self.assertEqual(captions, tuple((field.label, field.unit) for field in group.fields))
        workflow.submit_period(form.submission({
            field.key: value for field, value in zip(group.fields, raw_readings, strict=True)
        }))
        charge, = self.periods.read(household, '2026-01').charges
        self.assertEqual(Decimal(30 if migrated else 70), charge.calculated)
        self.assertEqual(quantities, {line.component_key: line.quantity for line in charge.lines})
        self.assertEqual({'custom'}, {line.unit for line in charge.lines})
        with self.conn:
            self.conn.execute("UPDATE utility_plan_roles SET title='Changed title' WHERE plan_id='three'")
        reopened = self.build()
        reopened.select_household(household)
        saved, = reopened.period_form('2026-01', amend=True).groups
        self.assertEqual(captions, tuple((field.label, field.unit) for field in saved.fields))
        report, = reopened.quick_report('2026-01').cards
        self.assertEqual(tuple(f'{title} ({unit}):' for title, unit in captions),
                         tuple(item.label for item in report.items if item.text in raw_readings))

    def test_catalogue_current_month_install_remove_and_reinstall_when_predecessor_unsaved(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'metered')
        household, _, _, stream = self.connect_catalogue_service(workflow, provider, 'metered', '2026-02', 'New connection')
        assert stream is not None
        for action, value in (('install', '100'), ('remove', '110'), ('install', '300'), ('remove', '305')):
            form = workflow.meter_form(stream, action)
            self.assertEqual('2026-02', form.preparation.operation_month)
            workflow.submit_meter(form, self.values(value))
        snapshot, = streams(workflow)
        for episode, opening, closing in zip(snapshot.episodes, ('100', '300'), ('110', '305'), strict=True):
            assert episode.closing is not None
            self.assertEqual(('2026-02', '2026-02'), (episode.opening.month, episode.closing.month))
            self.assertEqual((self.values(opening), self.values(closing)), (episode.opening_values, episode.closing_values))
        form = self.period_fixture_form(workflow, '2026-02')
        self.assertEqual((), form.groups)
        self.submit_period_fixture(workflow, form.submission({}))
        charge, = self.periods.read(household, '2026-02').charges
        self.assertEqual(Decimal('30'), charge.calculated)

    def test_catalogue_meter_absence_saves_provider_amount_without_calculation(self):
        now = datetime(2026, 2, 21)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now)
        provider = self.catalogue_service_fixture(workflow, 'metered')
        home, account, service, stream = self.connect_catalogue_service(
            workflow, provider, 'metered', '2026-01', 'Meter absence',
        )
        assert stream is not None

        def save_without_readings(month):
            form = self.period_fixture_form(workflow, month)
            self.assertEqual((), form.groups)
            self.submit_period_fixture(workflow, form.submission({}))
            charge, = self.periods.read(home, month).charges
            self.assertIsNone(charge.calculated)
            self.assertIsNone(charge.billed)
            self.assertEqual((), charge.lines)

        save_without_readings('2026-01')
        workflow.submit_meter(workflow.meter_form(stream, 'install'), self.values('100'))
        workflow.submit_meter(workflow.meter_form(stream, 'remove'), self.values('105'))
        february = self.period_fixture_form(workflow, '2026-02')
        self.submit_period_fixture(workflow, february.submission({}))
        final, = self.periods.read(home, '2026-02').charges
        self.assertEqual(Decimal('10'), final.calculated)

        now = datetime(2026, 4, 21)
        save_without_readings('2026-03')
        workflow.submit_billed(workflow.billed_form('2026-03', service).submission('42'))
        billed, = self.periods.read(home, '2026-03').charges
        self.assertEqual((None, Decimal('42'), ()), (billed.calculated, billed.billed, billed.lines))
        self.assertEqual(Decimal('-52'), workflow.account_settlement(account).balance)

    def test_catalogue_fixed_period_calculates_without_fields(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'fixed')
        household, _, _, _ = self.connect_catalogue_service(workflow, provider, 'fixed', '2026-01', 'Fixed')
        form = workflow.period_form()
        self.assertEqual((), form.groups)
        workflow.submit_period(form.submission({}))
        charge, = self.periods.read(household, '2026-01').charges
        self.assertEqual((Decimal('2'), None, 'catalogue-plan'), (charge.calculated, charge.billed, charge.plan_id))

    def test_catalogue_monthly_amount_requires_input_and_persists_explicit_zero(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        household, account, service, _ = self.connect_catalogue_service(workflow, provider, 'monthly_amount', '2026-01', 'Monthly amount')
        form = workflow.period_form()
        group, = form.groups
        field, = group.fields
        self.assertEqual(service, group.service_key)
        self.assertEqual((None, False, True), (field.initial, field.required, field.editable))
        before = self.facts()
        for values in ({}, {field.key: '-1'}, {field.key: 'NaN'}, {field.key: 'Infinity'}):
            with self.subTest(values=values):
                with self.assertRaises(ValidationError):
                    self.submit_period_fixture(workflow, form.submission(values))
                self.assertEqual(before, self.facts())
        self.submit_period_fixture(workflow, form.submission({field.key: '41,25'}))
        self.assertIn(
            'Усі дані внесено.',
            [reminder.message for reminder in workflow.dashboard().reminders],
        )
        following = self.period_fixture_form(workflow, '2026-02')
        next_field, = following.groups[0].fields
        self.assertIsNone(next_field.initial)
        self.submit_period_fixture(workflow, following.submission({next_field.key: '0'}))
        for month, value in (('2026-01', '41.25'), ('2026-02', '0')):
            charge, = self.periods.read(household, month).charges
            self.assertEqual((account, None, None, Decimal(value), 'billed', (), ()),
                             (charge.account_id, charge.plan_id, charge.calculated, charge.billed,
                              charge.obligation_basis, charge.lines, charge.inputs))
        self.assertEqual(-Decimal('41.25'), workflow.account_settlement(account).balance)
        self.assertEqual((), self.period_fixture_form(workflow, '2026-02').groups)

    def test_management_keeps_history_and_deletes_only_empty_households(self):
        workflow = self.build()
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        prior_period = self.periods.read(self.a, '2026-01')
        selected = workflow.select_household(self.a)
        empty = workflow.create_household(selected, 'Empty')
        management = workflow.enter_household_management()
        self.assertNotEqual(management, selected)
        self.assertEqual(self.store.workspace_context().household_id, self.a)
        with self.assertRaises(HouseholdConflictError):
            workflow.archive_household(selected, self.a)
        with self.assertRaises(HouseholdError):
            workflow.delete_household(management, empty.household_id, confirmed=False)
        self.assertEqual(len(workflow.list_households()), 3)
        service = self.services[self.a]
        self.store.set_activity(self.a, service.service_id, '2026-02', False, expected_revision=service.revision)
        workflow.archive_household(management, self.a)
        self.assertEqual(workflow.context, replace(management, workspace_kind='neutral',
                                                 household_id=None, selection_generation=management.selection_generation + 1))
        self.assertNotIn(self.a, {row.household_id for row in workflow.list_households()})
        self.assertEqual({row.household_id for row in workflow.list_household_management() if row.archived}, {self.a})
        self.assertEqual(self.build().context, self.store.workspace_context())
        self.assertIsNone(self.store.workspace_context().household_id)
        with self.assertRaises(HouseholdConflictError):
            workflow.select_household(self.a)
        with self.assertRaises(HouseholdError):
            workflow.delete_household(workflow.context, self.a, confirmed=True)
        self.assertIn(self.a, {row.household_id for row in workflow.list_household_management() if row.archived})
        self.assertEqual(self.periods.read(self.a, '2026-01'), prior_period)
        workflow.restore_household(workflow.context, self.a)
        workflow.select_household(self.a)
        self.assertEqual(self.periods.read(self.a, '2026-01'), prior_period)
        workflow.delete_household(workflow.context, empty.household_id, confirmed=True)
        self.assertEqual({row.household_id for row in workflow.list_households()}, {self.a, self.b})
    def test_builtin_projection_order_defaults_and_empty_sections(self):
        from core.metering import ChannelValue, MeasurementChannel, MeasurementStream

        household = self.store.create_household('Built-in').household_id
        account = self.store.create_account(household, 'Account').account_id
        specs = (
            ('electricity', 'Електрика', (('night', 'power', 'night'), ('day', 'power', 'day'))),
            ('gas', 'Газ (Споживання)', (('usage', 'gas', 'main'),)),
            ('water', 'Водоканал', (('supply', 'water', 'main'), ('drainage', 'water', 'main'))),
            ('garbage', 'Сміття', ()),
        )
        for stream, channels in (('power', (MeasurementChannel('night', 'night', 'кВт·год'), MeasurementChannel('day', 'day', 'кВт·год'))),
                                 ('gas', (MeasurementChannel('main', 'main', 'м³'),)),
                                 ('water', (MeasurementChannel('main', 'main', 'м³'),))):
            create_stream(self.meters, MeasurementStream(stream, household, channels))
        for order, (preset, title, bindings) in enumerate(specs):
            plan = self.store.create_plan(preset, title)
            create_preset_service(self.store, household, preset, title, '2026-01', account, plan.plan_id, bindings=bindings, sort_order=order)
        for stream in ('power', 'gas', 'water'):
            snapshot = self.meters.owned(self.conn, household, stream)
            self.meters.commit(self.meters.prepare(household, stream, 'install'), tuple(ChannelValue(c.channel_id, Decimal('100')) for c in snapshot.stream.channels))
        workflow = self.build()
        workflow.select_household(household)
        form = workflow.period_form('2026-01')
        self.assertEqual(['Електрика', 'Газ (Споживання)', 'Водоканал'], [g.title for g in form.groups])
        self.assertEqual([['Ніч', 'День'], ['Газ'], ['Вода']], [[f.label for f in g.fields] for g in form.groups])
        self.assertEqual(['кВт·год', 'кВт·год', 'м³', 'м³'], [f.unit for g in form.groups for f in g.fields])

    def test_projection_across_skipped_months_uses_last_saved_endpoint(self):
        from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods

        self.install(self.a, 'a', '90')
        self.save(self.a, '2026-09', '100')
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 12, 21))
        workflow.select_household(self.a)
        plan = workflow.plan_form(self.plan.plan_id)
        workflow.confirm_plan(workflow.preview_plan(plan, (SharedRateEdit('supply', '2026-11-01', Decimal('11')),)))
        form = workflow.period_form('2026-11')
        field, = form.groups[0].fields
        self.assertEqual(('Вода', 'stream.a.2026-11.main'), (field.label, field.key))
        workflow.submit_period(form.submission({field.key: '250'}))
        self.assertEqual(('2026-11', '2026-09'), self.periods.list_periods(self.a))
        reopened = HouseholdPeriods(SQLiteHouseholds(self.store.connection_factory))
        details = HouseholdPeriodReader(reopened, self.a).get_utility_details(
            '2026-11', self.services[self.a].service_id,
        )
        assert details is not None
        self.assertEqual(Decimal('1953'), details.calculated)
        reading, = details.readings
        self.assertEqual((Decimal('100'), Decimal('250')), (reading.previous, reading.value))

    def test_explicit_utility_shared_source_quantity_and_charges(self):
        from core.catalog import (
            ChargeKind,
            TariffComponentDefinition,
            TariffRateDefinition,
        )
        from core.households import MeasurementBinding, MeterCapability
        from core.service_catalogue import (
            ProviderOffering,
            ServiceType,
            TariffMeasurementRole,
            TariffPlan,
        )

        self.install(self.a, 'a')
        provider = self.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?',
            (self.accounts[self.a].supplier_account_id,)).fetchone()[0]
        create_service_type(self.store, ServiceType('custom-water', 'Custom', 'volume'))
        create_provider_offering(self.store, ProviderOffering('custom-offer', provider, 'custom-water'))
        rate = (TariffRateDefinition('2026-01-01', Decimal('2')),)
        components = (TariffComponentDefinition('usage', 'Usage', ChargeKind.METERED, 'м³', 'main', rate),
                      TariffComponentDefinition('extra', 'Extra', ChargeKind.FIXED, '', None, rate))
        create_offered_plan(self.store, TariffPlan('custom-plan', 'custom-offer', 'Custom', components,
            (TariffMeasurementRole('main', 'Main', 'м³'),)))
        binding = MeasurementBinding('prepared', 'usage', 'main', '2026-01', (MeterCapability('a', 'main', 'м³'),), 'single')
        service = create_offered_service(self.store, OfferedService(self.a, 'custom-water', 'custom-offer', 'custom-plan',
            self.accounts[self.a].account_id, '2026-01', 'Custom title', (binding,)))
        self.conn.execute('UPDATE household_services SET sort_order=1 WHERE service_id=?', (self.services[self.a].service_id,))
        self.conn.commit()
        workflow = self.build()
        workflow.select_household(self.a)
        form = workflow.period_form('2026-01')
        fields = [f for g in form.groups for f in g.fields]
        self.assertEqual(1, sum(f.key == 'stream.a.2026-01.main' for f in fields))
        custom = next(g for g in form.groups if g.title == 'Custom title')
        self.assertFalse(any('.quantity.' in f.key for f in custom.fields))
        owner = next(g for g in form.groups if any(f.key.startswith('stream.') for f in g.fields))
        assert owner.reading_status is not None
        self.assertIn('Custom title' if owner.title == 'Water' else 'Water', owner.reading_status)
        self.assertEqual('Custom title', owner.title)
        self.assertEqual('Основний', next(f.label for f in owner.fields if f.key.startswith('stream.')))
        workflow.submit_period(form.submission({f.key: '110' if f.key.startswith('stream.') else '3' for f in fields}))
        charges = {c.service_id: c.calculated for c in self.periods.read(self.a, '2026-01').charges}
        self.assertEqual(Decimal('22'), charges[service.service_id])
        self.assertEqual(Decimal('123'), charges[self.services[self.a].service_id])

    def test_projection_shared_source_and_submission(self):
        self.install(self.a, 'a')
        self.add_service(self.a, 'a', 'Shared water')
        workflow = self.build()
        workflow.select_household(self.a)
        form = workflow.period_form('2026-01')
        group, = form.groups
        assert group.reading_status is not None
        self.assertEqual({'Water', 'Shared water'}, {group.title, group.reading_status.removeprefix('Спільне джерело: ')})
        field, = group.fields
        self.assertEqual(('Вода', 'stream.a.2026-01.main'), (field.label, field.key))
        workflow.submit_period(form.submission({field.key: '110'}))
        self.assertEqual(2, len(self.periods.editor(self.a, '2026-01').services))

    def test_projection_split_streams_preserves_all_channels(self):
        household, _, _, _ = self.saved_role_fixture()
        workflow = self.build()
        workflow.select_household(household)
        form = self.period_fixture_form(workflow, '2026-02')
        group, = form.groups
        self.assertEqual(['Ніч 1', 'Ніч 2', 'День 1', 'День 2'], [field.label for field in group.fields])
        self.assertEqual(['stream.report-z-night.2026-02.main', 'stream.report-z-night.2026-02.spare',
                          'stream.report-a-day.2026-02.main', 'stream.report-a-day.2026-02.spare'],
                         [field.key for field in group.fields])
        self.submit_period_fixture(workflow, form.submission({field.key: '1000' for field in group.fields}))

    def test_saved_empty_month_history_survives_restart(self):
        household = self.store.create_household('Empty history').household_id
        workflow = self.build()
        workflow.select_household(household)
        form = self.period_fixture_form(workflow, '2026-02')
        self.submit_period_fixture(workflow, form.submission({}))
        reopened = self.build()
        reopened.select_household(household)
        for current in (workflow, reopened):
            period, = current.history().periods
            self.assertEqual('2026-02', period.period)
            self.assertEqual('0.00 грн', period.paid_total_display)
            self.assertTrue(period.actions)
            self.assertEqual((), period.services)
            self.assertEqual((), period.charges)
            self.assertEqual((), period.facts)
            self.assertEqual((), current.details('2026-02').utilities)

    def build(self):
        return build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2026, 2, 21))

    @staticmethod
    def payment_reversal(workflow, account):
        payment, *_ = payments(workflow, account)
        return workflow.history_reversal_form(workflow.context, account, 'payment', payment.fact_id)

    @staticmethod
    def adjustment_reversal(workflow, account):
        adjustment, *_ = adjustments(workflow, account)
        return workflow.history_reversal_form(workflow.context, account, 'adjustment', adjustment.fact_id)

    def prepared(self):
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        self.save(self.a, '2026-01', '110')
        self.save(self.b, '2026-01', '107')
        workflow = self.build()
        workflow.select_household(self.a)
        return workflow

    def facts(self):
        tables = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE 'household_%' OR name IN ('charges','payments','accounts','tariff_rates')) AND name != 'household_workspace_state'")]
        return {t: tuple(tuple(r) for r in self.conn.execute(f'SELECT * FROM {t} ORDER BY rowid')) for t in tables}

    def test_household_dashboard_ordinary_saved_charge(self):
        workflow = self.prepared()
        card = workflow.dashboard().cards[0]
        self.assertEqual(Decimal('123'), card.amounts[0].value)
        self.assertEqual('Рахунок не сплачено', card.status_label)
        self.assertEqual({ActionKey.BILLED, ActionKey.PAY, ActionKey.SKIP}, {a.key for a in card.actions})

    def test_account_correction_tracks_roles_and_keeps_booked_numbers(self):
        workflow = self.prepared()
        context = workflow.context
        account = self.accounts[self.a]
        personal = next(s for s in workflow.list_supplier_accounts() if s.supplier_account_id == account.supplier_account_id)
        duplicate = self.add_service(self.a, 'a', 'Water')
        self.store.assign_service(self.a, duplicate.service_id, '2026-02', account.account_id,
                                  self.plan.plan_id, expected_revision=duplicate.revision,
                                  submission_supplier_account_id=personal.supplier_account_id)
        form = workflow.account_correction_form(context, account.account_id)
        self.assertIn((duplicate.service_id, 'submission', 'current'),
                      {(u.service.service_id, u.role, u.status) for u in form.uses})
        self.assertEqual({self.services[self.a].service_id, duplicate.service_id}, {u.service.service_id for u in form.uses})
        frozen = self.periods.read(self.a, '2026-01').charges
        with self.assertRaises(ValidationError):
            workflow.account_correction_form(context, self.accounts[self.b].account_id)
        unchanged = workflow.submit_account_correction(form, title=account.title, account_number=' same text ')
        self.assertEqual(account, unchanged)
        self.conn.execute("CREATE TEMP TRIGGER test_correction_failure BEFORE UPDATE ON household_accounts BEGIN SELECT RAISE(ABORT,'late failure'); END")
        with self.assertRaises(ValidationError):
            workflow.submit_account_correction(form, title=account.title, account_number='will roll back')
        self.conn.execute('DROP TRIGGER test_correction_failure')
        self.assertEqual(form.supplier_account, workflow.account_correction_form(context, account.account_id).supplier_account)
        corrected = workflow.submit_account_correction(form, title=account.title, account_number=' 00042 ')
        self.assertEqual(account.revision + 1, corrected.revision)
        with self.assertRaises(ConflictError):
            workflow.submit_account_correction(form, title='Old form', account_number='800')
        self.assertEqual(frozen, self.periods.read(self.a, '2026-01').charges)
        self.save(self.a, '2026-02', '120')
        following = self.periods.read(self.a, '2026-02').charges
        self.assertEqual({'00042'}, {c.payment_account_text for c in following})
        self.assertEqual('00042', next(c for c in following if c.service_id == duplicate.service_id).submission_account_text)
        internal = workflow.create_account(context, 'Internal')
        internal_form = workflow.account_correction_form(context, internal.account_id)
        with self.assertRaises(ValidationError):
            workflow.submit_account_correction(internal_form, title='Bad', account_number='9')
        self.assertEqual('Corrected', workflow.submit_account_correction(internal_form, title=' Corrected ', account_number=None).title)
        retained = workflow.account_correction_form(context, corrected.account_id)
        self.add_service(self.a, 'a', 'Changed impact')
        with self.assertRaises(ConflictError):
            workflow.submit_account_correction(retained, title='Rejected', account_number='00042')
        retained = workflow.account_correction_form(context, corrected.account_id)
        workflow.select_household(self.b)
        workflow.select_household(self.a)
        with self.assertRaises(ConflictError):
            workflow.submit_account_correction(retained, title='Rejected', account_number='00042')

    def test_preset_payment_account_replacement_retains_each_displaced_identity(self):
        workflow = self.prepared()
        context = workflow.context
        service = self.services[self.a]
        original = self.accounts[self.a]
        first = workflow.create_account(context, 'First')
        second = workflow.create_account(context, 'Second')
        latest = workflow.create_account(context, 'Latest')
        with self.assertRaises(ValidationError):
            workflow.preview_account_replacement(context, service, '2026-01', first)
        later = self.store.assign_service(self.a, service.service_id, '2026-05', latest.account_id,
                                          self.plan.plan_id, expected_revision=service.revision)
        preview = workflow.preview_account_replacement(context, later, '2026-03', first)
        self.assertEqual((original, '2026-05'), (preview.old_account, preview.next_assignment_month))
        one = workflow.confirm_account_replacement(preview)
        with self.assertRaises(ConflictError):
            workflow.confirm_account_replacement(preview)
        two = workflow.confirm_account_replacement(workflow.preview_account_replacement(context, one, '2026-03', second))
        draft = NewPaymentAccount('New internal')
        pending = workflow.preview_account_replacement(context, two, '2026-03', draft)
        before = self.facts()
        with patch('adapters.sqlite_households.payment_accounts.configuration.sync_legacy_assignment_boundary', side_effect=HouseholdError('Late failure')):
            with self.assertRaises(ValidationError):
                workflow.confirm_account_replacement(pending)
        self.assertEqual(before, self.facts())
        workflow.confirm_account_replacement(pending)
        reopened = self.build()
        reopened_context = reopened.select_household(self.a)
        self.assertEqual({first.account_id, second.account_id}, set(reopened.displaced_account_ids(reopened_context, service.service_id)))
        self.assertEqual(original.account_id, reopened.resolve_service(service.service_id, '2026-02').assignment.account_id)
        self.assertEqual(latest.account_id, reopened.resolve_service(service.service_id, '2026-05').assignment.account_id)

    def test_canonical_payment_account_replacement_schedules_past_saved_month(self):
        workflow = self.build()
        provider = self.catalogue_service_fixture(workflow, 'monthly_amount')
        household, original, service_id, _ = self.connect_catalogue_service(
            workflow, provider, 'monthly_amount', '2026-02', 'Monthly account replacement',
        )
        context = workflow.select_household(household)
        service, = workflow.list_services()
        form = self.period_fixture_form(workflow, "2026-02")
        self.submit_period_fixture(workflow, form.submission({form.groups[0].fields[0].key: '20'}))
        with self.assertRaises(ValidationError):
            workflow.preview_account_replacement(context, service, '2026-03', NewPaymentAccount('Bad'))
        draft = NewPaymentAccount('Correct provider', provider, '0020')
        with self.assertRaises(ValidationError):
            workflow.preview_account_replacement(context, service, '2026-02', draft)
        retained = workflow.preview_account_replacement(context, service, '2026-03', draft)
        self.assertEqual(1, len(workflow.list_accounts()))
        workflow.confirm_account_replacement(retained)
        self.assertEqual(original, workflow.resolve_service(service_id, '2026-02').assignment.account_id)
        self.assertNotEqual(original, workflow.resolve_service(service_id, '2026-03').assignment.account_id)
        payment = workflow.payment_form('2026-02', service_id).financial_state
        assert payment is not None
        self.assertEqual(original, payment.account_id)
        workflow.execute_action(DesktopActionCommand(context, ActionKey.SKIP, '2026-02', service_id))
        workflow.execute_action(DesktopActionCommand(context, ActionKey.CANCEL_SKIP, '2026-02', service_id))
        workflow.submit_payment(workflow.payment_form('2026-02', service_id).submission(PaymentAmountChoice.BILLED))
        self.assertEqual(Decimal(0), workflow.account_settlement(original).balance)

    def test_garbage_calculation_and_billed_zero_settlement(self):
        from core.catalog import TariffRateDefinition
        from core.period_workflow import UtilityPeriodInput

        household = self.store.create_household('Waste').household_id
        account = self.store.create_account(household, 'Waste account')
        plan = self.store.create_plan('garbage', 'Waste rate', rates={'monthly': (TariffRateDefinition('2026-01-01', Decimal('47.06')),)})
        service = create_preset_service(self.store, household, 'garbage', 'Waste', '2026-02', account.account_id, plan.plan_id)
        self.save_period(self.period_editor(household, '2026-02'), (UtilityPeriodInput(service.service_id),))
        workflow = self.build()
        workflow.select_household(household)
        card = workflow.dashboard().cards[0]
        self.assertEqual(Decimal('47.06'), card.amounts[0].value)
        self.assertEqual('Фіксований тариф', card.description)
        form = workflow.financial_form('2026-01', account_id=account.account_id)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal('377.42'), reason='Opening credit'))
        card = workflow.dashboard().cards[0]
        self.assertEqual('Переплата рахунку: 330.36 грн', card.account_balance_display)
        self.assertEqual('Рахунок покрито переплатою', card.status_label)
        self.assertEqual(StatusTone.PAID, card.status_tone)
        self.assertEqual('Рахунок покрито переплатою', card.status_label)
        history = next(p for p in workflow.history().periods if p.period == '2026-02')
        self.assertEqual('Покрито переплатою', history.services[0].status_text)
        self.assertTrue(history.services[0].covered_by_credit)
        self.assertEqual(Decimal('47.06'), workflow.account_settlement(account.account_id).periods[0].amount)
        workflow.submit_billed(workflow.billed_form('2026-02', service.service_id).submission('0'))
        card = workflow.dashboard().cards[0]
        self.assertEqual(Decimal('47.06'), card.amounts[0].value)
        self.assertEqual('Немає нарахування за рахунком', card.status_label)
        self.assertEqual(Decimal('0'), workflow.account_settlement(account.account_id).periods[0].amount)

    def test_dashboard_full_payment_matches_history(self):
        workflow = self.prepared()
        service = self.services[self.a].service_id
        workflow.submit_payment(workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CALCULATED))
        history = next(p for p in workflow.history().periods if p.period == '2026-01')
        self.assertEqual(StatusTone.PAID, history.services[0].tone)
        self.assertEqual(StatusTone.PAID, workflow.dashboard().cards[0].status_tone)
        self.assertNotIn(ActionKey.PAY, {a.key for a in workflow.dashboard().cards[0].actions})

    def test_dashboard_source_partial_zero_and_account_full_payment(self):
        workflow = self.prepared()
        account = self.accounts[self.a].account_id
        service = self.services[self.a].service_id
        def source_payment(amount):
            form = workflow.financial_form('2026-01', service_id=service)
            workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal(amount), '2026-02-21'))
        source_payment('0')
        card = workflow.dashboard().cards[0]
        self.assertEqual('Рахунок не сплачено', card.status_label)
        self.assertEqual({ActionKey.BILLED, ActionKey.PAY}, {a.key for a in card.actions})
        source_payment('20')
        card = workflow.dashboard().cards[0]
        self.assertEqual('Рахунок частково сплачено', card.status_label)
        self.assertEqual(StatusTone.WARNING, card.status_tone)
        self.assertEqual({ActionKey.BILLED, ActionKey.PAY}, {a.key for a in card.actions})
        form = workflow.financial_form('2026-01', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal('103'), '2026-02-21'))
        self.assertEqual('Рахунок сплачено', workflow.dashboard().cards[0].status_label)
        self.assertEqual(StatusTone.PAID, next(p for p in workflow.history().periods if p.period == '2026-01').services[0].tone)

    def test_dashboard_carried_credit_and_later_payment(self):
        workflow = self.prepared()
        account = self.accounts[self.a].account_id
        form = workflow.financial_form('2025-12', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal('123'), reason='Opening credit'))
        before = self.facts()
        for current in (workflow, self.build()):
            if current is not workflow:
                current.select_household(self.a)
            card = current.dashboard().cards[0]
            history = next(p for p in current.history().periods if p.period == '2026-01')
            self.assertEqual('Рахунок покрито переплатою', card.status_label)
            self.assertIsNone(card.account_balance_display)
            self.assertEqual(StatusTone.PAID, history.services[0].tone)
            self.assertTrue(history.services[0].covered_by_credit)
            self.assertEqual({ActionKey.BILLED}, {a.key for a in card.actions})
            self.assertEqual(Decimal('123'), card.amounts[0].value)
            for action in card.actions:
                assert action.command is not None
                self.assertEqual(current.context, action.command.context)
        self.assertEqual(before, self.facts())

    def test_dashboard_no_obligation(self):
        workflow = self.prepared()
        service = self.services[self.a].service_id
        workflow.submit_billed(workflow.billed_form('2026-01', service).submission('0'))
        card = workflow.dashboard().cards[0]
        self.assertEqual('Немає нарахування за рахунком', card.status_label)
        self.assertEqual(StatusTone.NEUTRAL, card.status_tone)
        self.assertEqual({ActionKey.BILLED}, {a.key for a in card.actions})

    def test_dashboard_later_payment_settles_displayed_period(self):
        workflow = self.prepared()
        account = self.accounts[self.a].account_id
        form = workflow.financial_form('2026-02', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal('123'), '2026-02-21'))
        period = next(p for p in workflow.account_settlement(account).periods if p.period == '2026-01')
        self.assertEqual(Decimal('-123'), period.balance_as_of_period)
        card = workflow.dashboard().cards[0]
        self.assertEqual('Рахунок сплачено', card.status_label)
        self.assertIsNone(card.account_balance_display)
        self.assertEqual({ActionKey.BILLED}, {a.key for a in card.actions})
        history = next(p for p in workflow.history().periods if p.period == '2026-01')
        self.assertEqual(StatusTone.PAID, history.services[0].tone)

    def test_shared_account_dashboard_skip_and_payment_transitions(self):
        self.install(self.a, 'a')
        second = self.add_service(self.a, 'a', 'Drainage agreement')
        self.save(self.a, '2026-01', '110')
        workflow = self.build()
        workflow.select_household(self.a)
        first = self.services[self.a].service_id
        account = self.accounts[self.a].account_id

        def all_rows():
            tables = [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'household_workspace_state'")]
            return {table: tuple(tuple(row) for row in self.conn.execute(f'SELECT * FROM {table} ORDER BY rowid')) for table in tables}

        def observe(balance, skipped=False, paid=False):
            before = all_rows()
            for current in (workflow, self.build()):
                if current is not workflow:
                    current.select_household(self.a)
                screen = current.dashboard()
                cards = {c.service_key: c for c in screen.cards}
                self.assertEqual({first, second.service_id}, set(cards))
                self.assertEqual([Decimal('123'), Decimal('123')], [c.amounts[0].value for c in screen.cards])
                self.assertEqual(balance, current.account_settlement(account).balance)
                if balance > 0:
                    self.assertTrue(all(c.account_balance_display == f'Переплата рахунку: {balance:.2f} грн' for c in cards.values()))
                else:
                    self.assertTrue(all(c.account_balance_display is None for c in cards.values()))
                outstanding = balance < 0
                expected = {ActionKey.BILLED} | ({ActionKey.PAY} if outstanding else set()) | ({ActionKey.SKIP} if outstanding and not paid else set())
                self.assertEqual({ActionKey.CANCEL_SKIP} if skipped else expected,
                                 {a.key for a in cards[first].actions})
                self.assertEqual({ActionKey.BILLED} | ({ActionKey.PAY, ActionKey.SKIP} if outstanding else set()), {a.key for a in cards[second.service_id].actions})
                label = 'Рахунок покрито переплатою' if not outstanding else ('Рахунок частково сплачено' if balance == Decimal('-123') and not skipped else 'Рахунок не сплачено')
                self.assertEqual('Пропущено' if skipped else label, cards[first].status_label)
                self.assertEqual(label, cards[second.service_id].status_label)
                current.history()
            self.assertEqual(before, all_rows())

        observe(Decimal('-246'))
        workflow.execute_action(next(a.command for c in workflow.dashboard().cards if c.service_key == first for a in c.actions if a.key is ActionKey.SKIP))
        observe(Decimal('-123'), skipped=True)
        workflow.execute_action(next(a.command for c in workflow.dashboard().cards if c.service_key == first for a in c.actions))
        observe(Decimal('-246'))
        workflow.submit_billed(workflow.billed_form('2026-01', first).submission('123'))
        observe(Decimal('-246'))
        payment = workflow.payment_form('2026-01', first)
        workflow.submit_payment(payment.submission(PaymentAmountChoice.CALCULATED))
        observe(Decimal('-123'), paid=True)
        fact = payments(workflow, account)[0]
        reversal = workflow.history_reversal_form(workflow.context, account, 'payment', fact.fact_id)
        workflow.submit_financial(reversal.submission('Undo source payment'))
        observe(Decimal('-246'))
        form = workflow.financial_form('2026-01', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal('123'), '2026-02-21'))
        observe(Decimal('-123'))
        fact = payments(workflow, account)[0]
        workflow.submit_financial(workflow.history_reversal_form(workflow.context, account, 'payment', fact.fact_id).submission('Undo account payment'))
        form = workflow.financial_form('2026-01', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal('300'), reason='Credit'))
        self.assertTrue(all(ActionKey.PAY not in {a.key for a in c.actions} for c in workflow.dashboard().cards))
        observe(Decimal('54'))
        form = workflow.financial_form('2026-01', service_id=first)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal('0'), '2026-02-21'))
        observe(Decimal('54'), paid=True)
        fact = next(f for f in payments(workflow, account) if f.amount == 0)
        workflow.submit_financial(workflow.history_reversal_form(workflow.context, account, 'payment', fact.fact_id).submission('Undo zero source payment'))
        observe(Decimal('54'))

    def test_dashboard_consolidates_readings_and_keeps_payment_reminder(self):
        from tests.test_household_reminders import multi_stream_fixture
        expected = multi_stream_fixture(self)
        now = datetime(2026, 4, 20)
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: now)
        workflow.select_household(self.a)
        workflow.dashboard()
        before = tuple(self.conn.iterdump())
        for day, payment in ((20, 'Наближається термін оплати (до 20 числа)!'), (21, 'Термін оплати минув (до 20 числа)!')):
            now = datetime(2026, 4, day)
            reminders = workflow.dashboard().reminders
            missing = [r for r in reminders if r.title == 'Потрібні показники']
            self.assertEqual(1, len(missing))
            self.assertCountEqual(expected.split('\n'), missing[0].message.split('\n'))
            self.assertEqual([payment], [r.title for r in reminders if 'оплати' in r.title])
            self.assertEqual(before, tuple(self.conn.iterdump()))
        workflow.enter_household_management()
        self.conn.commit()
        workflow.select_household(self.a)
        self.conn.commit()
        self.assertCountEqual(expected.split('\n'), next(r.message for r in workflow.dashboard().reminders if r.title == 'Потрібні показники').split('\n'))
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_dashboard_previous_month_rollover_shared_stream_reminders(self):
        self.install(self.a, 'a')
        self.add_service(self.a, 'a', 'Hot water')
        workflow = build_desktop_workflow(self.store.connection_factory, clock=lambda: datetime(2027, 1, 21))
        workflow.select_household(self.a)
        missing = [r for r in workflow.dashboard().reminders if r.title == 'Потрібні показники']
        self.assertEqual(1, len(missing))
        self.assertIn('2026-12', missing[0].message)
        self.assertIn('Water', missing[0].message)
        self.assertIn('Hot water', missing[0].message)
        self.save(self.a, '2026-12', '220')
        before = self.facts()
        self.assertFalse(any(r.title == 'Потрібні показники' for r in workflow.dashboard().reminders))
        self.assertEqual(before, self.facts())

    def test_history_archived_unknown_and_shared_account_literal_facts(self):
        workflow = self.prepared()
        account, service = history_fixture(self, workflow)
        before = self.facts()
        history = workflow.history()
        self.assertEqual(['2026-02', '2026-01', '2025-12'], [p.period for p in history.periods])
        self.assertEqual({self.services[self.a].service_id, service}, {c.service_id for c in history.periods[0].charges})
        self.assertEqual('20.00 грн', history.periods[0].paid_total_display)
        self.assertEqual(before, self.facts())
        reopened = self.build()
        reopened.select_household(self.a)
        self.assertEqual(history, reopened.history())
        adjustment = workflow.financial_form('2025-12', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(adjustment, 'adjustment', Decimal('30'), reason='Credit'))
        self.assertEqual('16.00 грн', next(p for p in workflow.history().periods if p.period == '2025-12').paid_total_display)
        retained = workflow.history_reversal_form(workflow.context, account, 'payment', 'history-unassigned')
        workflow.submit_financial(retained.submission('Reverse payment-only month'))
        before = self.facts()
        for current in (workflow, reopened):
            period = next(p for p in current.history().periods if p.period == '2025-12')
            self.assertEqual('9.00 грн', period.paid_total_display)
            payments = [row for row in period.facts if row.fact.fact_id == 'history-unassigned']
            self.assertEqual(['7.00 грн', '-7.00 грн'], [row.amount_display for row in payments])
            self.assertEqual([False, True], [row.is_reversal for row in payments])
        self.assertEqual(before, self.facts())

    def test_history_all_facts_and_exact_reversal_are_read_only(self):
        workflow = self.prepared()
        account = self.accounts[self.a].account_id
        form = workflow.financial_form('2025-12', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'adjustment', Decimal('-30'), reason='Opening debt'))
        form = workflow.financial_form('2026-01', account_id=account)
        workflow.submit_financial(SubmitHouseholdFinancial(form, 'payment', Decimal('20'), '2026-02-02'))
        fact = payments(workflow, account)[0]
        retained = workflow.history_reversal_form(workflow.context, account, 'payment', fact.fact_id)
        before = self.facts()
        history = workflow.history()
        self.assertEqual(['2026-01', '2025-12'], [p.period for p in history.periods])
        self.assertEqual((), history.periods[1].actions)
        self.assertEqual('20.00 грн', history.periods[0].facts[0].amount_display)
        self.assertEqual(before, self.facts())
        workflow.submit_financial(retained.submission('Wrong payment'))
        rows = workflow.history().periods[0].facts
        self.assertEqual(['20.00 грн', '-20.00 грн'], [r.amount_display for r in rows])
        self.assertEqual([False, True], [r.is_reversal for r in rows])
        before = self.facts()
        with self.assertRaises(ConflictError):
            workflow.submit_financial(retained.submission('Replay'))
        with self.assertRaises(ConflictError):
            workflow.history_reversal_form(workflow.context, account, 'payment', fact.fact_id)
        self.assertEqual(before, self.facts())

    def test_financial_blank_custom_and_stale_revision_cross_desktop_seam(self):
        from application.desktop.contract import ValidationError
        workflow = self.prepared()
        service = self.services[self.a].service_id
        payment = workflow.payment_form('2026-01', service)
        before = self.facts()
        with self.assertRaises(ValidationError) as caught:
            workflow.submit_payment(payment.submission(PaymentAmountChoice.CUSTOM, ' '))
        self.assertEqual('payment.custom_amount', caught.exception.fields[0].field)
        self.assertEqual(before, self.facts())
        workflow.submit_billed(workflow.billed_form('2026-01', service).submission('125'))
        before = self.facts()
        with self.assertRaises(ConflictError):
            workflow.submit_payment(payment.submission(PaymentAmountChoice.CUSTOM, '25'))
        self.assertEqual(before, self.facts())

    def test_financial_field_rejections_preserve_complete_facts(self):
        from application.desktop.contract import ValidationError
        workflow = self.prepared()
        service, account = self.services[self.a].service_id, self.accounts[self.a].account_id
        payment = workflow.payment_form('2026-01', service)
        adjustment = workflow.balance_adjustment_form(account)
        billed = workflow.billed_form('2026-01', service)
        commands = [(lambda value=value: workflow.submit_payment(payment.submission(PaymentAmountChoice.CUSTOM, value)), 'payment.custom_amount') for value in ('', ' ', 'bad', '-1', 'NaN', 'Infinity')]
        commands += [(lambda: workflow.submit_billed(billed.submission(' ')), 'billed.amount'),
                     (lambda: workflow.submit_balance_adjustment(adjustment.submission('credit', '0', 'reason')), 'balance_adjustment.amount'),
                     (lambda: workflow.submit_balance_adjustment(adjustment.submission('credit', '10', ' ')), 'balance_adjustment.reason'),
                     (lambda: workflow.submit_balance_adjustment(adjustment.submission('credit', '10', 'reason', '2026-13')), 'balance_adjustment.period'),
                     (lambda: workflow.submit_balance_adjustment(adjustment.submission('unknown', '10', 'reason')), None)]
        before = self.facts()
        for action, field in commands:
            with self.subTest(field=field), self.assertRaises(ValidationError) as caught:
                action()
            if field:
                self.assertEqual(field, caught.exception.fields[0].field)
            self.assertEqual(before, self.facts())
        with self.assertRaises(ConflictError):
            workflow.submit_payment(payment.submission(PaymentAmountChoice.BILLED, ''))
        self.assertEqual(before, self.facts())
        workflow.submit_payment(payment.submission(PaymentAmountChoice.CUSTOM, '25'))
        workflow.submit_financial(self.payment_reversal(workflow, account).submission(' Duplicate '))
        workflow.submit_balance_adjustment(adjustment.submission('debt', '10', ' Debt '))
        self.assertEqual(Decimal('-133'), workflow.account_settlement(account).balance)
        workflow.submit_financial(self.adjustment_reversal(workflow, account).submission(' Correction '))
        self.assertEqual(Decimal('-123'), workflow.account_settlement(account).balance)

    def test_financial_dispatch_domain_errors_and_retained_authority(self):
        from unittest.mock import patch

        from adapters.household_ledger import HouseholdLedger
        from application.desktop.contract import ValidationError
        workflow = self.prepared()
        service, account = self.services[self.a].service_id, self.accounts[self.a].account_id
        payment = workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '25')
        before = self.facts()
        context = workflow.context
        assert payment.financial_state is not None and context is not None
        for command in (replace(payment, financial_state=None), replace(payment, financial_state=replace(payment.financial_state, service_id='foreign'))):
            with self.assertRaises(ValidationError):
                workflow.submit_payment(command)
            self.assertEqual(before, self.facts())
        with patch.object(HouseholdLedger, 'submit', side_effect=HouseholdConflictError('Late revision')):
            for action in (lambda: workflow.submit_payment(payment), lambda: workflow.submit_financial(SubmitHouseholdFinancial(workflow.financial_form('2026-01', account_id=account), 'payment', Decimal('1'), '2026-02-21')), lambda: workflow.execute_action(DesktopActionCommand(context, ActionKey.SKIP, '2026-01', service)), lambda: workflow.execute_action(DesktopActionCommand(context, ActionKey.CANCEL_SKIP, '2026-01', service))):
                with self.assertRaises(ConflictError):
                    action()
                self.assertEqual(before, self.facts())
        with patch.object(HouseholdLedger, 'financial_form_state', side_effect=HouseholdError('Invalid financial data')):
            for action in (lambda: workflow.payment_form('2026-01', service), lambda: workflow.financial_form('2026-01', account_id=account)):
                with self.assertRaises(ValidationError):
                    action()
                self.assertEqual(before, self.facts())
        with self.assertRaises(ValidationError):
            workflow.account_settlement('foreign')
        self.assertEqual(before, self.facts())

    def test_direct_financial_action_population_uses_desktop_errors(self):
        from application.desktop.contract import ValidationError
        workflow = self.prepared()
        account = self.accounts[self.a].account_id
        form = workflow.financial_form('2026-01', account_id=account)
        before = self.facts()
        invalid = (
            SubmitHouseholdFinancial(form, 'payment', Decimal('-1'), '2026-02-21'),
            SubmitHouseholdFinancial(form, 'adjustment', Decimal('0'), reason='reason'),
            SubmitHouseholdFinancial(form, 'reverse_payment', fact_id='foreign', reason='reason'),
            SubmitHouseholdFinancial(form, 'reverse_adjustment', fact_id='foreign', reason='reason'),
            SubmitHouseholdFinancial(form, 'skip'), SubmitHouseholdFinancial(form, 'cancel_skip'),
            SubmitHouseholdFinancial(form, 'billed', Decimal('1')),
        )
        for command in invalid:
            with self.subTest(action=command.action), self.assertRaises(ValidationError):
                workflow.submit_financial(command)
            self.assertEqual(before, self.facts())
        adjustment = workflow.balance_adjustment_form(account)
        self.conn.execute('UPDATE household_accounts SET revision=revision+1 WHERE account_id=?', (account,))
        self.conn.commit()
        before = self.facts()
        with self.assertRaises(ConflictError):
            workflow.submit_balance_adjustment(adjustment.submission('credit', '10', 'reason'))
        self.assertEqual(before, self.facts())

    def test_financial_late_errors_cover_all_existing_and_direct_dispatches(self):
        import sqlite3
        from unittest.mock import patch

        from adapters.household_ledger import HouseholdLedger
        from adapters.household_periods import HouseholdPeriodReader
        from application.desktop.contract import FieldProblem, ValidationError
        workflow = self.prepared()
        service, account = self.services[self.a].service_id, self.accounts[self.a].account_id
        workflow.submit_payment(workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '25'))
        workflow.submit_balance_adjustment(workflow.balance_adjustment_form(account).submission('credit', '10', 'reason'))
        payment = workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '10')
        billed = workflow.billed_form('2026-01', service).submission('125')
        reversal = self.payment_reversal(workflow, account)
        adjustment_reversal = self.adjustment_reversal(workflow, account)
        context = workflow.context
        assert context is not None
        adjustment = workflow.balance_adjustment_form(account)
        finance = workflow.financial_form('2026-01', account_id=account)
        mutations = (
            lambda: workflow.submit_billed(billed), lambda: workflow.submit_payment(payment),
            lambda: workflow.submit_financial(reversal.submission('reason')),
            lambda: workflow.submit_balance_adjustment(adjustment.submission('credit', '10', 'reason')),
            lambda: workflow.submit_financial(adjustment_reversal.submission('reason')),
            lambda: workflow.execute_action(DesktopActionCommand(context, ActionKey.SKIP, '2026-01', service)),
            lambda: workflow.execute_action(DesktopActionCommand(context, ActionKey.CANCEL_SKIP, '2026-01', service)),
            lambda: workflow.submit_financial(SubmitHouseholdFinancial(finance, 'payment', Decimal('10'), '2026-02-21')),
        )
        before = self.facts()
        for action in mutations:
            with patch.object(HouseholdLedger, 'submit', side_effect=HouseholdConflictError('Late revision')), self.assertRaises(ConflictError):
                action()
            self.assertEqual(before, self.facts())
        with patch.object(HouseholdLedger, 'get', side_effect=HouseholdError('Invalid data')), self.assertRaises(ValidationError):
            workflow.account_settlement(account)
        self.assertEqual(before, self.facts())
        for action in (lambda: workflow.billed_form('2026-01', service), lambda: workflow.payment_form('2026-01', service)):
            with patch.object(HouseholdPeriodReader, 'get_utility_details', side_effect=HouseholdError('Invalid saved data')), self.assertRaises(ValidationError):
                action()
            self.assertEqual(before, self.facts())
        retained = ValidationError('Specific field', (FieldProblem('payment.custom_amount', 'specific'),))
        for error in (retained, ValueError('Programming failure'), TypeError('Programming failure'), sqlite3.OperationalError('Environment failure')):
            with patch.object(HouseholdLedger, 'submit', side_effect=error), self.assertRaises(type(error)) as caught:
                workflow.submit_payment(payment)
            self.assertIs(error, caught.exception)
            self.assertEqual(before, self.facts())
        # Both adjustment submission and reversal retain the original account revision.
        self.conn.execute('UPDATE household_accounts SET revision=revision+1 WHERE account_id=?', (account,))
        self.conn.commit()
        before = self.facts()
        with self.assertRaises(ConflictError):
            workflow.submit_financial(adjustment_reversal.submission('reason'))
        self.assertEqual(before, self.facts())

    def test_decreasing_endpoint_crosses_desktop_error_seam_and_recovers(self):
        from application.desktop.contract import ValidationError

        self.install(self.a, 'a')
        workflow = self.build()
        workflow.select_household(self.a)
        form = workflow.period_form('2026-01')
        values = {f.key: '90' for g in form.groups for f in g.fields}
        before = self.facts()
        with self.assertRaises(ValidationError):
            workflow.submit_period(form.submission(values))
        self.assertEqual(before, self.facts())
        workflow.submit_period(form.submission({key: '110' for key in values}))
        self.assertEqual('123.00 грн', workflow.details('2026-01').summary.rows[-1].values[3])

    def test_period_domain_errors_during_build_rebuild_and_submit(self):
        from unittest.mock import patch

        from application.desktop.contract import ValidationError
        from core.period_workflow import PeriodCalculationError
        self.install(self.a, 'a')
        workflow = self.build()
        workflow.select_household(self.a)
        form = workflow.period_form('2026-01')
        command = form.submission({f.key: '110' for g in form.groups for f in g.fields})
        before = self.facts()
        for invalid in (replace(command, expected_metering_context=()), replace(command, period='2026-02')):
            with self.assertRaises(ValidationError):
                workflow.submit_period(invalid)
        with patch.object(workflow.household, 'month_form', side_effect=PeriodCalculationError('Configuration changed')):
            with self.assertRaises(ConflictError):
                workflow.period_form('2026-01')
            with self.assertRaises(ConflictError):
                workflow.submit_period(command)
        with patch.object(workflow.household, 'submit_month', side_effect=HouseholdConflictError('Late revision')):
            with self.assertRaises(ConflictError):
                workflow.submit_period(command)
        with patch.object(workflow.household, 'submit_month', side_effect=PeriodCalculationError('Complete current episode endpoints required')):
            with self.assertRaises(ValidationError):
                workflow.submit_period(command)
        self.assertEqual(before, self.facts())

    def test_validate_context_rejects_every_selection_roundtrip(self):
        workflow = self.prepared()
        retained = workflow.context
        workflow.validate_context(retained)
        before = self.facts()
        for select in (lambda: workflow.select_household(self.b), lambda: workflow.select_household(self.a), workflow.enter_household_management, lambda: workflow.select_household(self.a)):
            select()
            with self.assertRaises(ConflictError):
                workflow.validate_context(retained)
            with self.assertRaises(ConflictError):
                workflow.validate_context(None)
            workflow.validate_context(workflow.context)
        self.assertEqual(before, self.facts())

    def test_scoped_destinations_restart_and_session_generation(self):
        workflow = self.prepared()
        self.assertEqual('123.00 грн', workflow.details('2026-01').summary.rows[-1].values[3])
        for screen in (workflow.dashboard(), workflow.history(), workflow.details('2026-01'), workflow.quick_report('2026-01'), workflow.export_form()):
            self.assertEqual(workflow.context, screen.context)
        action = workflow.dashboard().cards[0].actions[0].command
        assert action is not None
        self.assertEqual(workflow.context, action.context)
        action = workflow.history().periods[0].actions[0].command
        assert action is not None
        self.assertEqual(workflow.context, action.context)
        reopened = self.build()
        assert reopened.context is not None
        self.assertEqual(self.a, reopened.context.household_id)
        self.assertEqual(0, reopened.context.selection_generation)
        reopened.select_household(self.b)
        self.assertEqual('87.00 грн', reopened.details('2026-01').summary.rows[-1].values[3])
        restarted = self.build()
        assert restarted.context is not None
        self.assertEqual(self.b, restarted.context.household_id)

    def test_existing_financial_forms_use_household_ledger_and_frozen_account(self):
        workflow = self.prepared()
        service = self.services[self.a].service_id
        workflow.submit_billed(workflow.billed_form('2026-01', service).submission('125'))
        workflow.submit_payment(workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '50'))
        self.assertEqual(Decimal('-73'), workflow.account_settlement(self.accounts[self.a].account_id).balance)
        reversal = self.payment_reversal(workflow, self.accounts[self.a].account_id)
        workflow.submit_financial(reversal.submission('test correction'))
        self.assertEqual(Decimal('-123'), workflow.account_settlement(self.accounts[self.a].account_id).balance)
        adjustment = workflow.balance_adjustment_form(self.accounts[self.a].account_id)
        workflow.submit_balance_adjustment(adjustment.submission('credit', '10', 'opening correction'))
        reversal = self.adjustment_reversal(workflow, self.accounts[self.a].account_id)
        workflow.submit_financial(reversal.submission('test correction'))
        self.assertEqual(Decimal('-123'), workflow.account_settlement(self.accounts[self.a].account_id).balance)
        workflow.select_household(self.b)
        self.assertEqual(Decimal('-87'), workflow.account_settlement(self.accounts[self.b].account_id).balance)

    def test_stale_forms_and_all_retained_command_families_reject_without_facts(self):
        workflow = self.prepared()
        service = self.services[self.a].service_id
        context = workflow.context
        assert context is not None
        account = self.accounts[self.a].account_id
        finance = workflow.financial_form('2026-01', service_id=service)
        billed = workflow.billed_form('2026-01', service).submission('99')
        payment = workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '10')
        workflow.submit_payment(payment)
        reversal = self.payment_reversal(workflow, account).submission('test')
        adjustment = workflow.balance_adjustment_form(account).submission('credit', '10', 'test')
        assignment = workflow.assignment_form(service, '2026-02')
        activity = workflow.activity_form(service, '2026-02', active=False)
        resume = workflow.resume_form(service, '2026-02')
        meter = workflow.meter_form('a', 'remove')
        plan = workflow.plan_form(self.plan.plan_id)
        preview = workflow.preview_plan(plan, (SharedRateEdit('supply', '2026-02-01', Decimal('11')),))
        month = self.period_fixture_form(workflow, '2026-02').submission({})
        export = workflow.export_form().submission('2026-01', '2026-01')
        workflow.select_household(self.b)
        before = self.facts()
        attempts = [
            lambda: workflow.submit_billed(billed), lambda: workflow.submit_payment(payment),
            lambda: workflow.submit_financial(reversal), lambda: workflow.submit_balance_adjustment(adjustment),
            lambda: workflow.submit_financial(SubmitHouseholdFinancial(finance, 'skip')),
            lambda: workflow.submit_assignment(assignment), lambda: workflow.submit_activity(activity),
            lambda: workflow.submit_resume(resume, ()), lambda: workflow.submit_meter(meter, ()),
            lambda: workflow.preview_plan(plan, ()),
            lambda: workflow.confirm_plan(preview), lambda: workflow.cancel_plan(preview),
            lambda: workflow.copy_plan(plan, 'copy'), lambda: self.submit_period_fixture(workflow, month),
            lambda: workflow.build_export(export), lambda: workflow.execute_action(DesktopActionCommand(context, ActionKey.SKIP, '2026-01', service)),
            lambda: workflow.create_household(context, 'stale'), lambda: workflow.create_supplier(context, 'stale'),
            lambda: workflow.create_account(context, 'stale'), lambda: workflow.create_supplier_account(context, 'foreign', 'x'),
            lambda: workflow.create_plan(context, 'water', 'stale'),
        ]
        for attempt in attempts:
            with self.subTest(attempt=attempts.index(attempt)):
                with self.assertRaises((ConflictError, HouseholdConflictError)):
                    attempt()
                self.assertEqual(before, self.facts())

    def test_household_accounts_assignments_and_plan_copy(self):
        workflow = self.prepared()
        context = workflow.context
        account = workflow.create_account(context, 'New account')
        assignment = workflow.assignment_form(self.services[self.a].service_id, '2026-02')
        workflow.submit_assignment(replace(assignment, account_id=account.account_id))
        copy = workflow.copy_plan(workflow.plan_form(self.plan.plan_id), 'Independent')
        self.assertIn(copy.plan_id, {p.plan_id for p in workflow.list_plans()})
        self.assertEqual({self.accounts[self.a].account_id, account.account_id}, {a.account_id for a in workflow.list_accounts()})

    def test_foreign_ids_rejected_across_charge_account_stream_service_and_export(self):
        workflow = self.prepared()
        before = self.facts()
        foreign = self.services[self.b].service_id
        context = workflow.context
        assert context is not None
        attempts = [lambda: workflow.billed_form('2026-01', foreign), lambda: workflow.payment_form('2026-01', foreign), lambda: workflow.assignment_form(foreign, '2026-02'), lambda: workflow.activity_form(foreign, '2026-02', active=False), lambda: workflow.resume_form(foreign, '2026-02'), lambda: workflow.meter_form('b', 'remove'), lambda: workflow.account_settlement(self.accounts[self.b].account_id), lambda: workflow.financial_form('2026-01', account_id=self.accounts[self.b].account_id), lambda: workflow.build_export(SubmitExport('2026-01', '2026-01', replace(context, household_id=self.b)))]
        for attempt in attempts:
            with self.assertRaises((ValueError, LookupError)):
                attempt()
        self.assertEqual(before, self.facts())

    def test_invalid_workspace_does_not_change_selection_or_persisted_state(self):
        workflow = self.prepared()
        context = workflow.context
        assert context is not None
        with self.assertRaises(HouseholdError):
            workflow.select_household('foreign')
        self.assertEqual(context, workflow.context)
        restarted = self.build()
        assert restarted.context is not None
        self.assertEqual(self.a, restarted.context.household_id)


    def test_metering_screen_is_scoped_to_selected_household(self):
        from application.desktop.metering_contract import HouseholdMeteringScreen
        workflow = self.prepared()
        before = self.facts()
        screen = workflow.metering_screen()
        assert isinstance(screen, HouseholdMeteringScreen)
        self.assertEqual(self.a, screen.household_id)
        self.assertEqual(workflow.context, screen.context)
        self.assertEqual({self.services[self.a].service_id}, {s.service.service_id for s in screen.services})
        self.assertEqual({'a'}, {s.stream.stream_id for s in screen.streams})
        with self.assertRaises(ConflictError):
            workflow.metering_screen(self.b)
        self.assertEqual(before, self.facts())

    def test_missing_meter_provider_billing_payment_and_manual_install_remove(self):
        workflow = self.build()
        workflow.select_household(self.a)
        self.assertEqual((), streams(workflow)[0].episodes)
        workflow.submit_period(workflow.period_form('2026-01').submission({}))
        service = self.services[self.a].service_id
        workflow.submit_billed(workflow.billed_form('2026-01', service).submission('42'))
        workflow.submit_payment(workflow.payment_form('2026-01', service).submission(PaymentAmountChoice.CUSTOM, '42'))
        self.assertEqual(Decimal('0'), workflow.account_settlement(self.accounts[self.a].account_id).balance)
        from core.metering import ChannelValue, MeasurementChannel
        stream = add_stream(workflow, (MeasurementChannel('main', 'main', 'м³'),))
        create_preset_service(self.store, self.a, 'water', 'Manual meter', '2026-02', self.accounts[self.a].account_id, self.plan.plan_id, bindings=(('supply', stream.stream.stream_id, 'main'), ('drainage', stream.stream.stream_id, 'main')))
        opened = workflow.submit_meter(workflow.meter_form(stream.stream.stream_id, 'install'), (ChannelValue('main', Decimal('100')),))
        self.assertEqual('2026-02', opened.episodes[0].opening.month)
        self.assertEqual(Decimal('100'), opened.episodes[0].opening_values[0].value)
        closed = workflow.submit_meter(workflow.meter_form(stream.stream.stream_id, 'remove'), (ChannelValue('main', Decimal('105')),))
        assert closed.episodes[0].closing is not None
        self.assertEqual('2026-02', closed.episodes[0].closing.month)
        self.assertEqual(0, self.conn.execute('SELECT count(*) FROM metering_activations').fetchone()[0])

    def test_public_facade_and_protocol_accounting_matches_accepted_families(self):
        from inspect import getmro

        from application.desktop.interfaces import DesktopWorkflows
        from application.desktop.workflow import DesktopWorkflow
        expected = set("""list_provider_offerings list_utility_plans create_provider rename_provider validate_context select_household financial_form submit_financial history_reversal_form execute_action account_settlement balance_adjustment_form submit_balance_adjustment period_form submit_period billed_form submit_billed payment_form submit_payment dashboard history details quick_report export_form build_export metering_screen list_households create_household list_suppliers create_supplier list_supplier_accounts create_supplier_account list_accounts create_account list_plans create_plan list_services service_histories resolve_service assignment_form submit_assignment activity_form disconnection_form submit_activity resume_form submit_resume meter_form submit_meter plan_form preview_plan confirm_plan cancel_plan copy_plan""".split())
        expected.update("""list_catalog_services list_provider_services prepare_service commit_service create_service_tariff_plan list_service_tariff_plans""".split())
        expected.update(('terminal_form', 'submit_terminal'))
        expected.update(('reporting_offset_form', 'submit_reporting_offset'))
        expected.update(('save_catalog_service_with_providers', 'getting_started'))
        expected.update(('displaced_account_ids', 'account_correction_form', 'submit_account_correction',
                         'preview_account_replacement', 'confirm_account_replacement'))
        expected.update(('list_provider_cutoffs', 'prepare_provider_cutoff', 'commit_provider_cutoff',
                         'list_available_provider_services', 'provider_availability_notices'))
        expected.update(('enter_household_management', 'list_household_management',
                         'archive_household', 'validate_archive_final_reading', 'restore_household', 'delete_household'))
        expected.update(('meter_installations', 'add_meter_installation', 'edit_meter_installation',
                         'remove_meter_installation', 'meter_binding_form', 'submit_meter_bindings'))
        actual = {name for name, value in vars(DesktopWorkflow).items() if not name.startswith('_') and callable(value)}
        protocol = {name for base in getmro(DesktopWorkflows) for name, value in vars(base).items() if not name.startswith('_') and callable(value)}
        self.assertEqual(expected, actual)
        self.assertEqual(expected, protocol)
