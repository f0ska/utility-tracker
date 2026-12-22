"""Shared catalogue and household subscription integration."""
import sqlite3
import unittest
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import db_households
import db_metering
import db_utility_configuration as configuration
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from application.catalogue_storage import (
    CatalogServiceCommand,
    ProviderServiceCommand,
)
from application.household_storage import (
    HouseholdStreamInput,
    NamedHouseholdMeterCreation,
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdError,
    MeasurementBinding,
    MeterCapability,
)
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
from core.period_workflow import UtilityPeriodInput
from core.service_catalogue import (
    CatalogService,
    ProviderService,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from db_migrations import _create_schema


class SharedServices(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE readings(period TEXT PRIMARY KEY)')
        self.conn.execute('CREATE TABLE tariffs(key TEXT PRIMARY KEY)')
        _create_schema(self.conn)
        self.conn.commit()
        db_metering.initialize(self.conn)
        db_households.initialize(self.conn)
        @contextmanager
        def factory():
            yield self.conn
        self.store = SQLiteHouseholds(factory)
        self.provider = self.store.create_supplier('Electricity').supplier_id
        self.other = self.store.create_supplier('Other').supplier_id
        for catalog in ('electric', 'water'):
            command = CatalogServiceCommand(CatalogService(catalog, catalog))
            self.store.commit_catalog_service(self.store.prepare_catalog_service(command))
            for provider in (self.provider, self.other):
                command = ProviderServiceCommand(ProviderService(provider, catalog))
                self.store.commit_provider_service(self.store.prepare_provider_service(command))
        component = TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, '', None, (TariffRateDefinition('2026-01-01', Decimal('20')),))
        self.store.create_service_tariff_plan(ServiceTariffPlan('one', self.provider, 'electric', 'One', (component,)))
        self.store.create_service_tariff_plan(ServiceTariffPlan('wrong', self.provider, 'water', 'Wrong', (component,)))
        self.homes = []
        for name in ('A', 'B'):
            h = self.store.create_household(name).household_id
            ext = self.store.create_supplier_account(h, self.provider, name)
            account = self.store.create_account(h, name, ext.supplier_account_id)
            self.homes.append((h, account.account_id))

    def test_catalogue_form_creates_and_edits_service_with_additive_provider_links(self):
        command = CatalogServiceCommand(CatalogService('internet', 'Internet'))
        with self.assertRaises(HouseholdError):
            self.store.save_catalog_service_with_providers(command, (), ())

        service = self.store.save_catalog_service_with_providers(
            command, (self.provider, self.provider), ('Electricity',),
        )
        links = self.store.list_provider_services(catalog_service_id=service.catalog_service_id)
        self.assertEqual(2, len(links))
        provider_ids = {link.provider_id for link in links}
        self.assertIn(self.provider, provider_ids)
        self.assertEqual({'Electricity'}, {
            provider.name for provider in self.store.list_suppliers() if provider.supplier_id in provider_ids
        })

        rename = CatalogServiceCommand(CatalogService('internet', 'Broadband'), service.revision)
        result = self.store.save_catalog_service_with_providers(rename, (self.other,), ())
        self.assertEqual(('internet', 'Broadband', 1), (result.catalog_service_id, result.title, result.revision))
        self.assertEqual(provider_ids | {self.other}, {
            link.provider_id for link in self.store.list_provider_services(catalog_service_id='internet')
        })
        with self.assertRaises(HouseholdConflictError):
            self.store.save_catalog_service_with_providers(rename, (), ('Stale draft',))
        self.assertNotIn('Stale draft', {provider.name for provider in self.store.list_suppliers()})

    def test_catalogue_form_rolls_back_service_providers_and_links_on_failed_insert(self):
        command = CatalogServiceCommand(CatalogService('internet', 'Internet'))
        before = (
            self.store.list_catalog_services(), self.store.list_suppliers(), self.store.list_provider_services(),
        )
        with self.assertRaises(HouseholdError):
            self.store.save_catalog_service_with_providers(command, ('missing',), ('New provider',))

        # Reject the new provider's membership only, after the service and existing link were inserted.
        self.conn.execute("""
            CREATE TRIGGER reject_new_membership BEFORE INSERT ON utility_provider_services
            WHEN (SELECT name FROM metering_suppliers WHERE supplier_id = NEW.provider_id) = 'New provider'
            BEGIN SELECT RAISE(ABORT, 'Membership rejected'); END
            """)
        with self.assertRaisesRegex(HouseholdError, 'Membership rejected'):
            self.store.save_catalog_service_with_providers(command, (self.provider,), ('New provider',))
        self.assertEqual(before, (
            self.store.list_catalog_services(), self.store.list_suppliers(), self.store.list_provider_services(),
        ))

    def test_shared_plan_and_independent_switch(self):
        services = []
        for h, account in self.homes:
            cmd = ServiceSetup(h, self.provider, account, 'fixed', '2026-01', 'electric', plan_id='one')
            services.append(self.store.commit_service(self.store.prepare_service(cmd)))
        self.assertNotEqual(services[0].service_id, services[1].service_id)
        self.assertEqual('electric', services[0].catalog_service_id)
        h, account = self.homes[0]
        change = ServiceChange(h, services[0].service_id, self.provider, account, 'monthly_amount', '2026-02')
        self.store.commit_service(self.store.prepare_service(change))
        self.assertIsNone(self.store.resolve_service(h, services[0].service_id, '2026-02').plan)
        self.assertEqual('one', self.store.resolve_service(*[self.homes[1][0], services[1].service_id, '2026-02']).assignment.plan_id)
        with self.assertRaises(HouseholdError):
            self.store.prepare_service(ServiceSetup(h, self.provider, account, 'fixed', '2026-03', 'electric', plan_id='wrong'))

    def test_shared_metered_tariff_periods_survive_independent_provider_switch(self):
        role = TariffMeasurementRole('meter:1', 'Energy', 'kWh')
        def plan(identity, provider, catalog, rate):
            component = TariffComponentDefinition(
                'energy', 'Energy', ChargeKind.METERED, 'kWh', 'meter:1',
                (TariffRateDefinition('2026-01-01', Decimal(rate)),),
            )
            self.store.create_service_tariff_plan(
                ServiceTariffPlan(identity, provider, catalog, identity, (component,), (role,))
            )
        plan('one-zone', self.provider, 'electric', '2')
        plan('other-zone', self.other, 'electric', '3')
        plan('water-zone', self.provider, 'water', '2')
        meters = HouseholdMetering(self.store, lambda: date(2026, 2, 15))
        now = [date(2026, 2, 15)]
        self.store._desktop_clock = lambda: now[0]
        periods = HouseholdPeriods(self.store)
        services = []
        bindings = []
        for index, (household, account) in enumerate(self.homes):
            stream_id = f'electric-meter-{index}'
            stream = MeasurementStream(stream_id, household, (MeasurementChannel('1', '1', '—'),))
            command = NamedHouseholdMeterCreation(stream, stream_id, 'electric')
            meters.commit_named_creation(meters.prepare_named_creation(command))
            binding = MeasurementBinding('new', 'energy', 'meter:1', '2026-01', (MeterCapability(stream_id, '1', 'kWh'),))
            bindings.append(binding)
            setup = ServiceSetup(household, self.provider, account, 'metered', '2026-01', 'electric', plan_id='one-zone', bindings=(binding,))
            services.append(self.store.commit_service(self.store.prepare_service(setup)))
            meters.commit(meters.prepare(household, stream_id, 'install'), (ChannelValue('1', Decimal('100')),))

        def save(index, month, reading):
            household = self.homes[index][0]
            editor = periods.editor(household, month)
            stream = editor.streams[0]
            inputs = (HouseholdStreamInput(stream.stream.stream_id, stream.episodes[0].episode_id,
                                           (ChannelValue('1', Decimal(reading)),)),)
            return periods.save(editor, (UtilityPeriodInput(services[index].service_id),), inputs).charges[0]

        first_a = save(0, '2026-01', '110')
        first_b = save(1, '2026-01', '120')
        self.assertEqual((first_a.calculated, first_b.calculated), (Decimal('20'), Decimal('40')))
        h, old_account = self.homes[0]
        external = self.store.create_supplier_account(h, self.other, 'new-provider')
        new_account = self.store.create_account(h, 'New provider', external.supplier_account_id)
        change = ServiceChange(h, services[0].service_id, self.other, new_account.account_id,
                               'metered', '2026-02', plan_id='other-zone', bindings=(
                                   MeasurementBinding(services[0].service_id, 'energy', 'meter:1', '2026-02', bindings[0].sources),))
        self.store.commit_service(self.store.prepare_service(change))
        now[0] = date(2026, 3, 15)
        second_a = save(0, '2026-02', '115')
        second_b = save(1, '2026-02', '125')
        self.assertEqual((second_a.calculated, second_b.calculated), (Decimal('15'), Decimal('10')))
        self.assertEqual((first_a.account_id, second_a.account_id), (old_account, new_account.account_id))
        self.assertEqual(self.store.resolve_service(self.homes[1][0], services[1].service_id, '2026-02').assignment.plan_id, 'one-zone')
        history = HouseholdLedger(self.store, h).history_snapshot().charges
        self.assertEqual({(charge.month, charge.provider_id, charge.plan_id) for charge in history},
                         {('2026-01', self.provider, 'one-zone'), ('2026-02', self.other, 'other-zone')})
        self.assertEqual(periods.read(h, '2026-01').charges[0].calculated, Decimal('20'))
        with self.assertRaises(HouseholdError):
            self.store.prepare_service(ServiceSetup(h, self.provider, old_account, 'metered', '2026-03', 'water', plan_id='water-zone', bindings=(MeasurementBinding('new', 'energy', 'meter:1', '2026-03', bindings[0].sources),)))

    def test_membership_required(self):
        h, account = self.homes[0]
        command = ProviderServiceCommand(ProviderService(self.provider, 'electric', False), 0)
        self.store.commit_provider_service(self.store.prepare_provider_service(command))
        with self.assertRaises(HouseholdError):
            self.store.prepare_service(ServiceSetup(h, self.provider, account, 'monthly_amount', '2026-01', 'electric'))

    def test_named_meter_and_explicit_source(self):
        h, account = self.homes[0]
        meters = HouseholdMetering(self.store)
        stream = MeasurementStream('meter', h, (MeasurementChannel('1', '1', '—'),))
        named = NamedHouseholdMeterCreation(stream, 'Meter', 'electric')
        result = meters.commit_named_creation(meters.prepare_named_creation(named))
        self.assertIsNone(result.service_type)
        component = TariffComponentDefinition('energy', 'Energy', ChargeKind.METERED, 'kWh', 'meter:1', (TariffRateDefinition('2026-01-01', Decimal('2')),))
        self.store.create_service_tariff_plan(ServiceTariffPlan('metered', self.provider, 'electric', 'Metered', (component,), (TariffMeasurementRole('meter:1', 'Energy', 'kWh'),)))
        binding = MeasurementBinding('new', 'energy', 'meter:1', '2026-01', (MeterCapability('meter', '1', 'kWh'),))
        setup = ServiceSetup(h, self.provider, account, 'metered', '2026-01', 'electric', plan_id='metered', bindings=(binding,))
        service = self.store.commit_service(self.store.prepare_service(setup))
        bindings = self.store.resolve_service(h, service.service_id, '2026-01').measurement_bindings
        assert bindings is not None
        self.assertEqual('meter', bindings[0].sources[0].stream_id)
        change = ServiceChange(h, service.service_id, self.provider, account, 'monthly_amount', '2026-02')
        self.store.commit_service(self.store.prepare_service(change))
        self.assertEqual((), self.store.resolve_service(h, service.service_id, '2026-02').measurement_bindings)

    def test_legacy_quantity_repair_preserves_old_interval(self):
        h, account = self.homes[0]
        legacy = self.store.create_plan('gas_dist', 'Historic', self.provider)
        self.conn.execute("INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title) VALUES ('legacy',?,'gas_dist',1,'Waste')", (h,))
        self.conn.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) VALUES (?,'legacy','2026-01',?,?)", (h, account, legacy.plan_id))
        self.conn.execute("INSERT INTO household_activity VALUES (?,'legacy','2026-01',1,0)", (h,))
        configuration.sync_service(self.conn, h, 'legacy')
        self.conn.execute("INSERT INTO household_periods(household_id,month) VALUES (?,'2026-01')", (h,))
        self.conn.execute("INSERT INTO household_write_scope VALUES (?,'2026-01','legacy','period_save')", (h,))
        self.conn.execute("INSERT INTO household_charges(household_id,month,service_id,account_id,plan_id,assignment_month,preset_key,preset_version,title,calculated,obligation_basis) VALUES (?,'2026-01','legacy',?,?,'2026-01','gas_dist',1,'Waste','10','calculated')", (h, account, legacy.plan_id))
        self.conn.execute('DELETE FROM household_write_scope')
        self.conn.commit()
        before = tuple(self.conn.execute('SELECT * FROM household_charges').fetchone())
        change = ServiceChange(h, 'legacy', self.provider, account, 'monthly_amount', '2026-02', catalog_service_id='electric')
        result = self.store.commit_service(self.store.prepare_service(change))
        self.assertEqual(('legacy', 'electric'), (result.service_id, result.catalog_service_id))
        self.assertEqual('legacy_quantity', self.store.resolve_service(h, 'legacy', '2026-01').assignment.billing_method)
        self.assertEqual('monthly_amount', self.store.resolve_service(h, 'legacy', '2026-02').assignment.billing_method)
        self.assertEqual(before, tuple(self.conn.execute('SELECT * FROM household_charges').fetchone()))
        with self.assertRaises(HouseholdError):
            self.store.prepare_service(ServiceChange(h, 'legacy', self.provider, account, 'monthly_amount', '2026-03', catalog_service_id='water'))

    def test_legacy_repair_fixed_rollback_and_stale_preparation(self):
        h, account = self.homes[0]
        legacy = self.store.create_plan('gas_dist', 'Historic', self.provider)
        self.conn.execute("INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title) VALUES ('legacy-fixed',?,'gas_dist',1,'Gas')", (h,))
        self.conn.execute("INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) VALUES (?,'legacy-fixed','2026-01',?,?)", (h, account, legacy.plan_id))
        self.conn.execute("INSERT INTO household_activity VALUES (?,'legacy-fixed','2026-01',1,0)", (h,))
        configuration.sync_service(self.conn, h, 'legacy-fixed')
        self.conn.commit()
        change = ServiceChange(h, 'legacy-fixed', self.provider, account, 'fixed', '2026-02', plan_id='one', catalog_service_id='electric')
        prepared = self.store.prepare_service(change)
        before = tuple(self.conn.iterdump())
        with patch.object(configuration, 'write_assignment_boundary', side_effect=RuntimeError('failure')):
            with self.assertRaises(RuntimeError):
                self.store.commit_service(prepared)
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.store.commit_service(prepared)
        self.assertEqual('legacy_quantity', self.store.resolve_service(h, 'legacy-fixed', '2026-01').assignment.billing_method)
        self.assertEqual('fixed', self.store.resolve_service(h, 'legacy-fixed', '2026-02').assignment.billing_method)
        with self.assertRaises(HouseholdError):
            self.store.commit_service(prepared)
