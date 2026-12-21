"""Literal lifecycle and replacement outcomes, independent of pricing helpers."""
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import db_households
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_households.collection import (
    pending_terminal_settlements,
    prepare_resource_stop,
    prepare_terminal_settlement,
)
from adapters.sqlite_metering import SQLiteMetering
from application.catalogue_storage import CatalogServiceCommand, ProviderServiceCommand
from application.household_storage import (
    HouseholdStreamInput,
    MeterMetadata,
    ServiceChange,
    ServiceSetup,
)
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import (
    HouseholdConflictError,
    HouseholdContext,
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
from core.metering_records import MeteringStorageError
from core.period_workflow import UtilityPeriodInput
from core.service_catalogue import (
    CatalogService,
    ProviderService,
    ServiceTariffPlan,
    TariffMeasurementRole,
)
from tests.test_household_periods import HouseholdFixture


class HouseholdMeteringTests(HouseholdFixture):
    def disconnect(self, final='2026-01', service=None):
        service = service or self.services[self.a]
        return self.store.disconnect_service(self.a, service.service_id, final, expected_revision=service.revision)

    def test_final_D_collection_inactive_empty_and_fresh_equal_or_lower_R(self):
        for opening in ('110', '4'):
            with self.subTest(opening=opening):
                if opening == '4':
                    self.setUp()
                self.install(self.a, 'a')
                disabled = self.disconnect()
                final = self.save(self.a, '2026-01', '110')
                snapshot = self.meters.list_streams(self.a)[0]
                self.assertIsNotNone(snapshot.episodes[0].closing)
                assert snapshot.episodes[0].closing is not None
                self.assertEqual(snapshot.episodes[0].closing.month, '2026-01')
                self.assertEqual(snapshot.episodes[0].closing_values, self.values('110'))
                self.assertEqual(snapshot.episodes[0].readings, ())
                self.assertEqual(self.periods.editor(self.a, '2026-02').streams, ())
                self.assertEqual(self.save(self.a, '2026-02').charges, ())
                self.assertEqual(('a',), self.meters.prepare_resume(self.a, disabled.service_id, '2026-03').required_opening_stream_ids)
                with self.assertRaisesRegex(HouseholdError, 'opening required'):
                    self.meters.resume(self.a, disabled.service_id, '2026-03', (), expected_revision=disabled.revision)
                self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values(opening)),), expected_revision=disabled.revision)
                resumed = self.meters.list_streams(self.a)[0]
                self.assertEqual(len(resumed.episodes), 2)
                self.assertNotEqual(resumed.episodes[0].episode_id, resumed.episodes[1].episode_id)
                self.assertEqual(resumed.episodes[1].opening.month, '2026-03')
                self.assertEqual(resumed.episodes[1].opening_values, self.values(opening))
                result = self.save(self.a, '2026-03', str(Decimal(opening) + 5))
                self.assertEqual(result.charges[0].calculated, Decimal('63'))
                self.assertEqual(self.periods.read(self.a, '2026-01'), final)

    def _reopen_on_disk(self, *, legacy=False) -> SQLiteHouseholds:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'legacy.sqlite'
        with closing(sqlite3.connect(path)) as target:
            self.conn.backup(target)
            if legacy:
                target.execute('DROP TABLE household_meter_installations')
                target.execute('DROP TABLE household_manual_meter_bindings')
            target.commit()
        with closing(sqlite3.connect(path)) as target:
            db_households.initialize(target)

        @contextmanager
        def connection():
            with closing(sqlite3.connect(path)) as conn:
                yield conn

        return SQLiteHouseholds(connection)

    def _legacy_upgrade_on_disk(self) -> HouseholdMetering:
        return HouseholdMetering(self._reopen_on_disk(legacy=True))

    def test_legacy_episode_ownership_survives_restart_and_saved_resumption(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values('5')),), expected_revision=disabled.revision)
        upgraded = self._legacy_upgrade_on_disk()
        installation, = upgraded.meter_installations(self.a)
        self.assertTrue(installation.installed)
        self.assertEqual(2, len(installation.episode_ids))
        self.assertEqual(('2026-03', '2026-01', '2026-01'), tuple(row.month for row in installation.history))
        self.save(self.a, '2026-03', '8')
        installed, = self._legacy_upgrade_on_disk().meter_installations(self.a)
        self.assertEqual(installation.installation_id, installed.installation_id)
        self.assertEqual(installation.episode_ids, installed.episode_ids)
        self.assertEqual(Decimal(8), installed.history[0].values[0].value)

    def test_legacy_physical_removal_before_resume_stays_separate(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        self.meters.commit(self.meters.prepare(self.a, 'a', 'remove'), self.values('115'))
        disabled = self.disconnect('2026-02')
        self.meters.resume(self.a, disabled.service_id, '2026-04', (('a', self.values('5')),), expected_revision=disabled.revision)
        archived, installed = self._legacy_upgrade_on_disk().meter_installations(self.a)
        self.assertFalse(archived.installed)
        self.assertTrue(installed.installed)
        self.assertEqual((Decimal(115), Decimal(110), Decimal(100)), tuple(row.values[0].value for row in archived.history))
        self.assertEqual((Decimal(5),), tuple(row.values[0].value for row in installed.history))

    def two_water_meter_groups(self):
        context = HouseholdContext('household', self.a, 1)
        supplier = self.plan.supplier_id
        assert supplier is not None
        command = CatalogServiceCommand(CatalogService('water', 'Вода'))
        self.store.commit_catalog_service(self.store.prepare_catalog_service(command))
        membership = ProviderServiceCommand(ProviderService(supplier, 'water'))
        self.store.commit_provider_service(self.store.prepare_provider_service(membership))
        roles = tuple(TariffMeasurementRole(f'water:{group}:main', group, 'м³') for group in ('cold', 'hot'))
        rates = (TariffRateDefinition('2026-01-01', Decimal(1)),)
        plan = ServiceTariffPlan('two-water-groups', supplier, 'water', 'Вода', tuple(
            TariffComponentDefinition(role.title, role.title, ChargeKind.METERED, 'м³', role.role_key, rates)
            for role in roles
        ), roles)
        self.store.create_service_tariff_plan(plan)
        a, b, c = tuple(self.meters.add_meter_installation(
            self.a, month, 'water', MeterMetadata(name, '', ('',), None), (Decimal(0),),
        ) for name, month in (('A', '2026-01'), ('B', '2026-01'), ('C', '2026-02')))
        sources = tuple(MeterCapability(meter.snapshot.stream.stream_id, 'main', 'м³') for meter in (a, b, c))
        setup = ServiceSetup(self.a, supplier, self.accounts[self.a].account_id, 'metered', '2026-01',
                             'water', 'Вода', plan.plan_id, bindings=tuple(
                                 MeasurementBinding('new', role.title, role.role_key, '2026-01', (source,))
                                 for role, source in zip(roles, sources[:2], strict=True)
                             ))
        service = self.store.commit_service(self.store.prepare_service(setup))
        return context, service, sources

    def test_displaced_cold_meter_cannot_enter_hot_group(self):
        context, service, (a, b, c) = self.two_water_meter_groups()
        month = '2026-02'

        def read_form():
            return self.meters.meter_binding_form(context, service.service_id, month)

        form = read_form()
        cold, hot = form.bindings
        cold_c = replace(cold, effective_month=month, sources=(c,))
        hot_ab = replace(hot, effective_month=month, sources=(a, b), operation='SUM')
        with self.assertRaisesRegex(HouseholdError, 'груп'):
            self.meters.submit_meter_bindings(form, (cold_c, hot_ab))
        self.assertEqual(form, read_form())
        self.meters.submit_meter_bindings(form, (cold_c,))
        form = read_form()
        with self.assertRaisesRegex(HouseholdError, 'груп'):
            self.meters.submit_meter_bindings(form, (hot_ab,))
        self.assertEqual(form, read_form())

    def prepare_water_provider_switch(self, context, service, cold, hot, *, month='2026-02'):
        supplier = self.store.create_supplier('New provider').supplier_id
        membership = ProviderServiceCommand(ProviderService(supplier, 'water'))
        self.store.commit_provider_service(self.store.prepare_provider_service(membership))
        personal = self.store.create_supplier_account(self.a, supplier, 'number')
        account = self.store.create_account(self.a, 'New account', personal.supplier_account_id)
        source_plan = next(plan for plan in self.store.list_service_tariff_plans()
                           if plan.plan_id == 'two-water-groups')
        destination = replace(
            source_plan, plan_id='reordered-water', provider_id=supplier,
            components=tuple(replace(component, key=key) for component, key in zip(
                reversed(source_plan.components), ('cold', 'hot'), strict=True,
            )),
        )
        self.store.create_service_tariff_plan(destination)
        return ServiceChange(
            self.a, service.service_id, supplier, account.account_id, 'metered', month, destination.plan_id,
            installation_context=context, bindings=tuple(
                MeasurementBinding(service.service_id, component.key, component.channel_key or '',
                                   month, sources, 'SUM' if len(sources) > 1 else 'single')
                for component, sources in zip(destination.components, (hot, cold), strict=True)
            ),
        )

    def test_manual_legacy_day_binding_rejects_night_register_atomically(self):
        context = HouseholdContext('household', self.a, 1)
        provider = self.plan.supplier_id
        assert provider is not None
        service = CatalogServiceCommand(CatalogService('legacy-electricity', 'Електрика'))
        self.store.commit_catalog_service(self.store.prepare_catalog_service(service))
        membership = ProviderServiceCommand(ProviderService(provider, 'legacy-electricity'))
        self.store.commit_provider_service(self.store.prepare_provider_service(membership))
        unit = 'кВт·год'
        plan = ServiceTariffPlan(
            'legacy-day', provider, 'legacy-electricity', 'Денний тариф',
            (TariffComponentDefinition('day', 'День', ChargeKind.METERED, unit, 'day',
                                       (TariffRateDefinition('2026-01-01', Decimal(1)),)),),
            (TariffMeasurementRole('day', 'День', unit),),
        )
        self.store.create_service_tariff_plan(plan)
        meter = self.meters.add_meter_installation(
            self.a, '2026-01', 'electricity', MeterMetadata('Двозонний', '', ('Ніч', 'День'), None),
            (Decimal(0), Decimal(0)),
        )
        stream = meter.snapshot.stream.stream_id
        day = MeasurementBinding('new', 'day', 'day', '2026-01', (MeterCapability(stream, 'day', unit),))
        command = ServiceSetup(self.a, provider, self.accounts[self.a].account_id, 'metered', '2026-01',
                               'legacy-electricity', 'Електрика', plan.plan_id, bindings=(day,))
        configured = self.store.commit_service(self.store.prepare_service(command))
        form = self.meters.meter_binding_form(context, configured.service_id, '2026-02')
        self.assertEqual(('day',), tuple(choice.channel_id for choice in form.choices))
        before = tuple(self.conn.iterdump())
        forged = replace(day, agreement_id=configured.service_id, effective_month=form.month,
                         sources=(MeterCapability(stream, 'night', unit),))
        with self.assertRaisesRegex(HouseholdError, 'регістр'):
            self.meters.submit_meter_bindings(form, (forged,))
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_manual_legacy_ordinal_binding_rejects_night_register_atomically(self):
        context = HouseholdContext('household', self.a, 1)
        provider = self.plan.supplier_id
        assert provider is not None
        service = CatalogServiceCommand(CatalogService('legacy-electricity', 'Електрика'))
        self.store.commit_catalog_service(self.store.prepare_catalog_service(service))
        membership = ProviderServiceCommand(ProviderService(provider, 'legacy-electricity'))
        self.store.commit_provider_service(self.store.prepare_provider_service(membership))
        unit = 'кВт·год'
        plan = ServiceTariffPlan(
            'legacy-day', provider, 'legacy-electricity', 'Денний тариф',
            (TariffComponentDefinition('day', 'День', ChargeKind.METERED, unit, '1',
                                       (TariffRateDefinition('2026-01-01', Decimal(1)),)),),
            (TariffMeasurementRole('1', 'День', unit),),
        )
        self.store.create_service_tariff_plan(plan)
        meter = self.meters.add_meter_installation(
            self.a, '2026-01', 'electricity', MeterMetadata('Двозонний', '', ('Ніч', 'День'), None),
            (Decimal(0), Decimal(0)),
        )
        stream = meter.snapshot.stream.stream_id
        day = MeasurementBinding('new', 'day', '1', '2026-01', (MeterCapability(stream, 'day', unit),))
        command = ServiceSetup(self.a, provider, self.accounts[self.a].account_id, 'metered', '2026-01',
                               'legacy-electricity', 'Електрика', plan.plan_id, bindings=(day,))
        configured = self.store.commit_service(self.store.prepare_service(command))
        form = self.meters.meter_binding_form(context, configured.service_id, '2026-02')
        self.assertEqual(('day',), tuple(choice.channel_id for choice in form.choices))
        before = tuple(self.conn.iterdump())
        forged = replace(day, agreement_id=configured.service_id, effective_month=form.month,
                         sources=(MeterCapability(stream, 'night', unit),))
        with self.assertRaisesRegex(HouseholdError, 'лічильник'):
            self.meters.submit_meter_bindings(form, (forged,))
        self.assertEqual(before, tuple(self.conn.iterdump()))

        conflicting = replace(command, title='Суперечлива послуга', bindings=(
            replace(day, operation='SUM', sources=day.sources + forged.sources),
        ))
        old_service = self.store.commit_service(self.store.prepare_service(conflicting))
        conflict_form = self.meters.meter_binding_form(context, old_service.service_id, '2026-02')
        self.assertEqual((), conflict_form.groups)
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'лічильник'):
            self.meters.submit_meter_bindings(conflict_form, (replace(
                day, agreement_id=old_service.service_id, effective_month=conflict_form.month,
            ),))
        self.assertEqual(before, tuple(self.conn.iterdump()))

        fresh = self.meters.add_meter_installation(
            self.a, '2026-02', 'electricity', MeterMetadata('Новий', '', ('Ніч', 'День'), None),
            (Decimal(0), Decimal(0)),
        )
        self.meters.create_stream(MeasurementStream('empty-electricity', self.a, (
            MeasurementChannel('night', 'night', unit), MeasurementChannel('day', 'day', unit),
        )))
        empty_binding = replace(day, sources=(MeterCapability('empty-electricity', 'day', unit),))
        empty_service = self.store.commit_service(self.store.prepare_service(replace(
            command, title='Послуга без встановлення', bindings=(empty_binding,),
        )))
        empty_form = self.meters.meter_binding_form(context, empty_service.service_id, '2026-02')
        self.assertEqual(
            {(stream, 'day'), (fresh.snapshot.stream.stream_id, 'day')},
            {(choice.stream_id, choice.channel_id) for choice in empty_form.choices},
        )
        replacement = replace(empty_binding, agreement_id=empty_service.service_id,
                              effective_month=empty_form.month, sources=day.sources)
        self.meters.submit_meter_bindings(empty_form, (replacement,))
        self.assertEqual((replacement,), self.meters.meter_binding_form(
            context, empty_service.service_id, empty_form.month,
        ).bindings)

        original = next(item for item in self.meters.meter_installations(self.a)
                        if item.installation_id == meter.installation_id)
        self.meters.remove_meter_installation(self.a, original, '2026-02', (Decimal(0), Decimal(0)), None)
        removal_form = self.meters.meter_binding_form(context, configured.service_id, '2026-02')
        self.assertEqual((fresh.snapshot.stream.stream_id,), tuple(choice.stream_id for choice in removal_form.choices))
        form = self.meters.meter_binding_form(context, configured.service_id, '2026-03')
        self.assertEqual((), form.bindings)
        source, = form.choices
        self.assertEqual((fresh.snapshot.stream.stream_id, 'day'), (source.stream_id, source.channel_id))
        replacement = replace(forged, effective_month=form.month,
                              sources=(MeterCapability(source.stream_id, source.channel_id, unit),))
        self.meters.submit_meter_bindings(form, (replacement,))
        self.assertEqual((replacement,), self.meters.meter_binding_form(context, configured.service_id, form.month).bindings)

    def test_manual_main_electricity_accepts_single_register_with_historical_key(self):
        context = HouseholdContext('household', self.a, 1)
        provider = self.plan.supplier_id
        assert provider is not None
        service = CatalogServiceCommand(CatalogService('electricity', 'Електрика'))
        self.store.commit_catalog_service(self.store.prepare_catalog_service(service))
        membership = ProviderServiceCommand(ProviderService(provider, 'electricity'))
        self.store.commit_provider_service(self.store.prepare_provider_service(membership))
        unit = 'кВт·год'
        role = 'electricity:meter:main'
        plan = ServiceTariffPlan(
            'electricity-main', provider, 'electricity', 'Електрика',
            (TariffComponentDefinition('energy', 'Електрика', ChargeKind.METERED, unit, role,
                                       (TariffRateDefinition('2026-01-01', Decimal(1)),)),),
            (TariffMeasurementRole(role, 'Електрика', unit),),
        )
        self.store.create_service_tariff_plan(plan)
        with patch('adapters.household_metering.meter_register_purposes', return_value=('1',)):
            original = self.meters.add_meter_installation(
                self.a, '2026-01', 'electricity', MeterMetadata('Старий', '', ('',), None), (Decimal(0),),
            )
        capability = MeterCapability(original.snapshot.stream.stream_id, '1', unit)
        binding = MeasurementBinding('new', 'energy', role, '2026-01', (capability,))
        command = ServiceSetup(self.a, provider, self.accounts[self.a].account_id, 'metered', '2026-01',
                               'electricity', 'Електрика', plan.plan_id, bindings=(binding,),
                               installation_context=context)
        configured = self.store.commit_service(self.store.prepare_service(command))
        form = self.meters.meter_binding_form(context, configured.service_id, '2026-02')
        self.assertEqual((capability,), form.groups[0].choices[0].sources)

    def test_manual_preset_sum_rejects_same_unit_gas_and_preserves_water_sum(self):
        self.install(self.a, 'a')
        context = HouseholdContext('household', self.a, 1)
        service = self.services[self.a]
        water, gas = tuple(self.meters.add_meter_installation(
            self.a, '2026-02', resource, MeterMetadata(resource, '', ('',), None), (Decimal(0),),
        ) for resource in ('water', 'gas'))
        form = self.meters.meter_binding_form(context, service.service_id, '2026-02')
        original = MeterCapability('a', 'main', 'м³')
        def replacement(meter):
            source = MeterCapability(meter.snapshot.stream.stream_id, 'main', 'м³')
            return tuple(replace(binding, effective_month=form.month, sources=(original, source),
                                 operation='SUM') for binding in form.bindings)
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'сумісний'):
            self.meters.submit_meter_bindings(form, replacement(gas))
        self.assertEqual(before, tuple(self.conn.iterdump()))
        self.meters.submit_meter_bindings(form, replacement(water))
        saved = self.meters.meter_binding_form(context, service.service_id, form.month).bindings
        self.assertEqual({'supply', 'drainage'}, {binding.component_key for binding in saved})
        self.assertTrue(all(binding.operation == 'SUM' and set(binding.sources) == set(replacement(water)[0].sources)
                            for binding in saved))

    def test_provider_switch_rejects_displaced_source_in_other_group_atomically(self):
        context, service, (a, _, c) = self.two_water_meter_groups()
        switch = self.prepare_water_provider_switch(context, service, (c,), (a,))
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'груп'):
            self.store.commit_service(self.store.prepare_service(switch))
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_provider_switch_cannot_infer_two_replaced_groups_from_local_group_text(self):
        context, service, (_, _, c) = self.two_water_meter_groups()
        meter = self.meters.add_meter_installation(
            self.a, '2026-02', 'water', MeterMetadata('D', '', ('',), None), (Decimal(0),),
        )
        d = MeterCapability(meter.snapshot.stream.stream_id, 'main', 'м³')
        switch = self.prepare_water_provider_switch(context, service, (c,), (d,))
        before = tuple(self.conn.iterdump())
        with self.assertRaisesRegex(HouseholdError, 'однозначну групу'):
            self.store.commit_service(self.store.prepare_service(switch))
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_provider_switch_with_reordered_keys_retains_replacement_final(self):
        self.check_reordered_provider_switch('switch-replaces')

    def test_provider_switch_after_manual_replacement_retains_pending_final(self):
        self.check_reordered_provider_switch('manual-first')

    def test_provider_switch_after_removal_retains_recorded_final(self):
        self.check_reordered_provider_switch('removal-first')

    def test_backdated_provider_switch_preserves_later_manual_replacement(self):
        self.check_reordered_provider_switch('switch-backdated')

    def check_reordered_provider_switch(self, order):
        context, service, (a, b, c) = self.two_water_meter_groups()
        self.install(self.a, 'a', value='0')
        self.save(self.a, '2026-01', '3')
        replacement_month = '2026-02'
        if order == 'switch-backdated':
            replacement_month = '2026-03'
            for snapshot in self.meters.list_streams(self.a):
                if snapshot.stream.stream_id in ('a', a.stream_id, b.stream_id):
                    self.save_reading(
                        snapshot.stream.stream_id, snapshot.episodes[-1].episode_id,
                        MonthlyReading('2026-02', self.values('4')), expected_revision=snapshot.revision,
                    )
            meter = self.meters.add_meter_installation(
                self.a, replacement_month, 'water', MeterMetadata('D', '', ('',), None), (Decimal(0),),
            )
            c = MeterCapability(meter.snapshot.stream.stream_id, 'main', 'м³')
        if order in ('manual-first', 'switch-backdated'):
            form = self.meters.meter_binding_form(context, service.service_id, replacement_month)
            cold = next(binding for binding in form.bindings if binding.role_key == 'water:cold:main')
            self.meters.submit_meter_bindings(form, (
                replace(cold, effective_month=replacement_month, sources=(c,)),
            ))
        def remove_old():
            old = next(item for item in self.meters.meter_installations(self.a)
                       if item.snapshot.stream.stream_id == a.stream_id)
            self.meters.remove_meter_installation(self.a, old, replacement_month, (Decimal(6),), None)

        if order == 'removal-first':
            remove_old()
        switch = self.prepare_water_provider_switch(
            context, service, (a,) if order == 'switch-backdated' else (c,), (b,),
            month='2026-02',
        )
        self.store.commit_service(self.store.prepare_service(switch))
        if order != 'removal-first':
            remove_old()
        binding = self.store.resolve_service(self.a, service.service_id, replacement_month).measurement_bindings
        self.assertEqual({'water:cold:main': {a, c}, 'water:hot:main': {b}},
                         {item.role_key: set(item.sources) for item in binding or ()})
        next_month = '2026-04' if replacement_month == '2026-03' else '2026-03'
        binding = self.store.resolve_service(self.a, service.service_id, next_month).measurement_bindings
        self.assertEqual({'water:cold:main': {c}, 'water:hot:main': {b}},
                         {item.role_key: set(item.sources) for item in binding or ()})
        editor = self.periods.editor(self.a, replacement_month)
        readings = tuple(HouseholdStreamInput(
            snapshot.stream.stream_id, snapshot.episodes[-1].episode_id,
            self.values('8' if snapshot.stream.stream_id == c.stream_id else '5'),
        ) for snapshot in editor.streams if snapshot.episodes[-1].closing is None)
        period = self.save_period(editor, tuple(UtilityPeriodInput(item.service.service_id)
                                                for item in editor.services), readings)
        charge = next(item for item in period.charges if item.service_id == service.service_id)
        self.assertEqual(13 if replacement_month == '2026-02' else 11, charge.calculated)

    def test_physical_replacement_adds_both_meter_deltas_and_expires_old_source(self):
        old_snapshot = self.install(self.a, 'a')
        old, = self.meters.meter_installations(self.a)
        service = self.services[self.a]
        self.save(self.a, '2026-01', '110')
        old, = self.meters.meter_installations(self.a)
        archived = self.meters.remove_meter_installation(self.a, old, '2026-02', (Decimal(115),), None)
        with self.assertRaisesRegex(HouseholdError, 'Лічильник знято'):
            self.meters.prepare(self.a, old.snapshot.stream.stream_id, 'install')
        self.assertEqual((archived,), self.meters.meter_installations(self.a))
        metadata = MeterMetadata('Replacement', 'serial', ('',), date(2026, 2, 5))
        fresh = self.meters.add_meter_installation(self.a, '2026-02', 'water', metadata, (Decimal(10),))
        form = self.meters.meter_binding_form(HouseholdContext('household', self.a, 1), service.service_id, '2026-02')
        self.assertEqual({fresh.snapshot.stream.stream_id}, {choice.stream_id for choice in form.choices})
        self.assertEqual((), self.store.resolve_service(self.a, service.service_id, '2026-03').bindings)
        new_source = MeterCapability(fresh.snapshot.stream.stream_id, 'main', 'м³')
        self.meters.submit_meter_bindings(form, tuple(
            replace(binding, effective_month='2026-02', sources=(new_source,)) for binding in form.bindings
        ))
        with self.store.transaction() as conn:
            early = prepare_terminal_settlement(conn, self.a, service.service_id, '2026-02', date(2026, 2, 5),
                                                closure_date=date(2026, 2, 1))
            actual = prepare_terminal_settlement(conn, self.a, service.service_id, '2026-02', date(2026, 2, 5),
                                                 closure_date=date(2026, 2, 5))
        assert early is not None and actual is not None
        self.assertFalse(early.actionable)
        self.assertTrue(actual.actionable)
        self.assertCountEqual([source.snapshot.stream.stream_id for source in actual.sources],
                              [old_snapshot.stream.stream_id, new_source.stream_id])
        editor = self.periods.editor(self.a, '2026-02')
        result = self.save_period(editor, (UtilityPeriodInput(service.service_id),), (
            HouseholdStreamInput(new_source.stream_id, fresh.episode_ids[0], self.values('17')),
        ))
        self.assertEqual(Decimal(147), result.charges[0].calculated)
        details = HouseholdPeriodReader(self.periods, self.a).get_utility_details('2026-02', service.service_id)
        assert details is not None
        self.assertCountEqual(((Decimal(110), Decimal(115)), (Decimal(10), Decimal(17))),
                              tuple((reading.previous, reading.value) for reading in details.readings))
        with self.reporting_clock('2026-02'):
            with self.assertRaisesRegex(HouseholdConflictError, 'збереженого нарахування'):
                self.periods.prepare_terminal(self.a, service.service_id, date(2026, 2, 15), resource_stop=True)
            month_end = self.periods.prepare_terminal(
                self.a, service.service_id, date(2026, 2, 28), resource_stop=True,
            )
            earlier = replace(month_end, closure_date=date(2026, 2, 15))
            for readings in ((), (HouseholdStreamInput(new_source.stream_id, fresh.episode_ids[0], self.values('15')),)):
                with self.assertRaisesRegex(HouseholdConflictError, 'збереженого нарахування'):
                    self.periods.commit_terminal(earlier, readings)
            self.assertEqual(self.periods.read(self.a, '2026-02'), result)
        with self.reporting_clock('2026-02'), self.store.transaction(write=True) as conn:
            with self.assertRaisesRegex(HouseholdConflictError, 'збереженого нарахування'):
                prepare_terminal_settlement(
                    conn, self.a, service.service_id, '2026-02', date(2026, 3, 1),
                    closure_date=date(2026, 2, 5),
                )
            reused = prepare_terminal_settlement(
                conn, self.a, service.service_id, '2026-02', date(2026, 3, 1),
                closure_date=date(2026, 2, 28),
            )
            assert reused is not None
            self.assertIsNotNone(reused.saved_charge)
            self.assertEqual(self.periods.save_terminal(conn, reused), result)
        account = self.store.create_account(self.a, 'Replacement account')
        current = next(item for item in self.store.list_services(self.a) if item.service_id == service.service_id)
        self.store.assign_service(self.a, service.service_id, '2026-03', account.account_id,
                                  self.plan.plan_id, expected_revision=current.revision)
        resolved = self.store.resolve_service(self.a, service.service_id, '2026-03')
        self.assertEqual((('drainage', new_source.stream_id), ('supply', new_source.stream_id)),
                         tuple(sorted((binding.component_key, binding.stream_id) for binding in resolved.bindings)))
        following = self.save(self.a, '2026-03', '20')
        self.assertEqual(Decimal(39), following.charges[0].calculated)
        self.assertEqual(result, self.periods.read(self.a, '2026-02'))
        self.assertEqual(old_snapshot.episodes[0].episode_id, archived.installation_id)
        self.assertFalse(archived.installed)

    def test_rebinding_before_removal_preserves_replaced_meter_contribution(self):
        old_snapshot = self.install(self.a, 'a')
        service = self.services[self.a]
        previous = self.save(self.a, '2026-01', '110')
        old, = self.meters.meter_installations(self.a)
        metadata = MeterMetadata('Replacement', 'serial', ('',), date(2026, 2, 5))
        fresh = self.meters.add_meter_installation(self.a, '2026-02', 'water', metadata, (Decimal(10),))
        form = self.meters.meter_binding_form(HouseholdContext('household', self.a, 1), service.service_id, '2026-02')
        new_source = MeterCapability(fresh.snapshot.stream.stream_id, 'main', 'м³')
        self.meters.submit_meter_bindings(form, tuple(
            replace(binding, effective_month='2026-02', sources=(new_source,)) for binding in form.bindings
        ))
        self.store = self._reopen_on_disk()
        self.meters = HouseholdMetering(self.store, lambda: date(2026, 2, 15))
        self.periods = HouseholdPeriods(self.store)
        old = next(i for i in self.meters.meter_installations(self.a)
                   if i.installation_id == old.installation_id)
        archived = self.meters.remove_meter_installation(self.a, old, '2026-02', (Decimal(115),), None)
        editor = self.periods.editor(self.a, '2026-02')
        result = self.save_period(editor, (UtilityPeriodInput(service.service_id),), (
            HouseholdStreamInput(new_source.stream_id, fresh.episode_ids[0], self.values('17')),
        ))
        self.assertEqual(Decimal(147), result.charges[0].calculated)
        details = HouseholdPeriodReader(self.periods, self.a).get_utility_details('2026-02', service.service_id)
        assert details is not None
        self.assertCountEqual(((Decimal(110), Decimal(115)), (Decimal(10), Decimal(17))),
                              tuple((reading.previous, reading.value) for reading in details.readings))
        following = self.save(self.a, '2026-03', '20')
        self.assertEqual(Decimal(39), following.charges[0].calculated)
        self.assertEqual(old_snapshot.episodes[0].episode_id, archived.installation_id)
        self.assertFalse(archived.installed)
        self.assertEqual(previous, self.periods.read(self.a, '2026-01'))

    def test_preset_cannot_select_removed_meter(self):
        self.install(self.a, 'a')
        old, = self.meters.meter_installations(self.a)
        self.meters.remove_meter_installation(self.a, old, '2026-01', (Decimal(115),), None)
        with self.assertRaisesRegex(HouseholdError, 'знятий'):
            self.add_service(self.a, 'a', 'Second service')

    def test_preset_cannot_select_legacy_removed_meter(self):
        self.install(self.a, 'a')
        self.meters.commit(self.meters.prepare(self.a, 'a', 'remove'), self.values('115'))
        with self.assertRaisesRegex(HouseholdError, 'знятий'):
            self.add_service(self.a, 'a', 'Second service')

    def test_standalone_lifecycle_preserves_unrelated_saved_period(self):
        self.install(self.a, 'a')
        month = '2026-01'
        saved = self.save(self.a, month, '110')
        installed = self.meters.add_meter_installation(
            self.a, month, 'water', MeterMetadata('Spare', '', ('',), None), (Decimal(20),),
        )
        removed = self.meters.remove_meter_installation(self.a, installed, month, (Decimal(23),), None)
        self.assertFalse(removed.installed)
        self.assertEqual((Decimal(23), Decimal(20)), tuple(row.values[0].value for row in removed.history))
        self.assertEqual(saved, self.periods.read(self.a, month))

    def test_custom_installation_preserves_each_register_unit(self):
        meter = self.meters.add_meter_installation(
            self.a, '2026-01', 'custom', MeterMetadata('Heat', '', ('Heat', 'Water'), None),
            (Decimal(5), Decimal(6)), ('Gcal', 'м³'),
        )
        self.assertEqual(('Gcal', 'м³'), tuple(c.unit for c in meter.snapshot.stream.channels))

    def test_physical_removal_during_dormancy_preserves_accounting_endpoint(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        final = self.save(self.a, '2026-01', '110')
        inactive = self.save(self.a, '2026-02')
        dormant, = self.meters.meter_installations(self.a)
        self.assertTrue(dormant.installed)
        archived = self.meters.remove_meter_installation(
            self.a, dormant, '2026-02', (Decimal(114),), date(2026, 2, 8)
        )
        self.assertFalse(archived.installed)
        self.assertEqual(dormant.snapshot, archived.snapshot)
        self.assertEqual(inactive, self.periods.read(self.a, '2026-02'))
        self.assertEqual(final, self.periods.read(self.a, '2026-01'))
        self.assertEqual(('2026-02', '2026-01', '2026-01'), tuple(row.month for row in archived.history))
        prepared = self.meters.prepare_resume(self.a, disabled.service_id, '2026-03')
        self.assertEqual((), prepared.required_opening_stream_ids)
        self.meters.commit_resume(prepared, ())
        self.assertEqual((archived.installation_id,), tuple(i.installation_id for i in self.meters.meter_installations(self.a)))
        self.assertIsNone(self.save(self.a, '2026-03').charges[0].calculated)

    def test_first_binding_later_than_installation_uses_opening(self):
        initial = self.meters.add_meter_installation(
            self.a, '2026-01', 'water', MeterMetadata('New', '', ('',), None), (Decimal(10),)
        )
        service = self.services[self.a]
        form = self.meters.meter_binding_form(HouseholdContext('household', self.a, 1), service.service_id, '2026-02')
        stream = initial.snapshot.stream.stream_id
        self.meters.submit_meter_bindings(form, tuple(
            replace(binding, effective_month='2026-02', sources=(MeterCapability(stream, 'main', 'м³'),))
            for binding in form.bindings
        ))
        editor = self.periods.editor(self.a, '2026-02')
        inputs = (UtilityPeriodInput(service.service_id),)
        episode = initial.episode_ids[0]
        current = HouseholdStreamInput(stream, episode, self.values('17'))
        result = self.save_period(editor, inputs, (current,))
        self.assertEqual(Decimal(87), result.charges[0].calculated)

        self.meters = HouseholdMetering(self.store, lambda: date(2026, 3, 15))
        metadata = MeterMetadata('Replacement', '', ('',), None)
        replacement = self.meters.add_meter_installation(self.a, '2026-03', 'water', metadata, (Decimal(10),))
        replacement_stream = replacement.snapshot.stream.stream_id
        form = self.meters.meter_binding_form(HouseholdContext('household', self.a, 1), service.service_id, '2026-03')
        self.meters.submit_meter_bindings(form, tuple(
            replace(binding, effective_month='2026-03', sources=(MeterCapability(replacement_stream, 'main', 'м³'),))
            for binding in form.bindings
        ))
        old = next(item for item in self.meters.meter_installations(self.a)
                   if item.installation_id == initial.installation_id)
        self.meters.remove_meter_installation(self.a, old, '2026-03', (Decimal(22),), None)
        march = self.save_period(self.periods.editor(self.a, '2026-03'), inputs, (
            HouseholdStreamInput(replacement_stream, replacement.episode_ids[0], self.values('17')),
        ))
        self.assertEqual(Decimal(147), march.charges[0].calculated)
        details = HouseholdPeriodReader(self.periods, self.a).get_utility_details('2026-03', service.service_id)
        assert details is not None
        self.assertCountEqual(((Decimal(17), Decimal(22)), (Decimal(10), Decimal(17))),
                              tuple((reading.previous, reading.value) for reading in details.readings))
        self.assertEqual(Decimal(39), self.save(self.a, '2026-04', '20').charges[0].calculated)
        self.assertEqual(result, self.periods.read(self.a, '2026-02'))

    def test_independent_meter_metadata_retains_history_and_rejects_stale_edits(self):
        metadata = MeterMetadata('Cold', 'same', ('',), None)
        first = self.meters.add_meter_installation(self.a, '2026-01', 'water', metadata, (Decimal(10),))
        with self.assertRaises(HouseholdError):
            self.meters.remove_meter_installation(self.a, first, '2026-01', (Decimal(9),), None)
        archived = self.meters.remove_meter_installation(self.a, first, '2026-01', (Decimal(12),), None)
        revised = self.meters.edit_meter_installation(self.a, archived, replace(metadata, name='Archived'))
        with self.assertRaises(HouseholdConflictError):
            self.meters.edit_meter_installation(self.a, archived, metadata)
        second = self.meters.add_meter_installation(self.a, '2026-01', 'water', metadata, (Decimal(2),))
        self.assertNotEqual(first.installation_id, second.installation_id)
        self.assertEqual((revised, second), self.meters.meter_installations(self.a))
        self.assertEqual(('final', 'opening'), tuple(entry.kind for entry in revised.history))

    def test_missing_final_D_blocks_resumption_and_rolls_back_activity(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        with self.assertRaisesRegex(HouseholdError, 'Final active endpoints'):
            self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values('3')),), expected_revision=disabled.revision)
        self.assertFalse(self.store.resolve_service(self.a, disabled.service_id, '2026-03').activity.active)
        self.assertIsNone(self.meters.list_streams(self.a)[0].episodes[0].closing)
        self.save(self.a, '2026-01', '110')
        self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values('3')),), expected_revision=disabled.revision)
        self.assertTrue(self.store.resolve_service(self.a, disabled.service_id, '2026-03').activity.active)

    def test_other_active_consumer_keeps_shared_stream_and_episode(self):
        self.install(self.a, 'a')
        other = self.add_service(self.a, 'a', 'Hot')
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        february = self.save(self.a, '2026-02', '115')
        self.assertEqual([c.service_id for c in february.charges], [other.service_id])
        self.assertIsNone(self.meters.list_streams(self.a)[0].episodes[0].closing)
        self.assertEqual((), self.meters.prepare_resume(self.a, disabled.service_id, '2026-03').required_opening_stream_ids)
        self.meters.resume(self.a, disabled.service_id, '2026-03', (), expected_revision=disabled.revision)
        march = self.save(self.a, '2026-03', '120')
        self.assertEqual([c.calculated for c in march.charges], [Decimal('63'), Decimal('63')])
        self.assertEqual(len(self.meters.list_streams(self.a)[0].episodes), 1)

    def test_terminal_preparation_scopes_shared_stop_and_pending_agreements(self):
        snapshot = self.install(self.a, 'a')
        first = self.services[self.a]
        other = self.add_service(self.a, 'a', 'Shared')
        with self.store.transaction() as conn:
            stop = prepare_resource_stop(conn, self.a, first.service_id, '2026-01', date(2026, 1, 15),
                                         closure_date=date(2026, 1, 15))
        self.assertCountEqual(stop.service_ids, [first.service_id, other.service_id])
        self.assertEqual(len(stop.settlements), 2)
        for item in stop.settlements:
            self.assertTrue(item.actionable)
            self.assertEqual([value.month for value in item.sources[0].missing_endpoints], ['2026-01'])
        self.disconnect()
        with self.store.transaction() as conn:
            pending = pending_terminal_settlements(conn, self.a, 'a', date(2026, 1, 15))
            ready = pending_terminal_settlements(conn, self.a, 'a', date(2026, 2, 1))
        self.assertEqual([item.service.service.service_id for item in pending], [first.service_id])
        self.assertFalse(pending[0].actionable)
        self.assertTrue(ready[0].actionable)
        self.save_reading(
            'a', snapshot.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
            expected_revision=snapshot.revision,
        )
        with self.store.transaction() as conn:
            complete = pending_terminal_settlements(conn, self.a, 'a', date(2026, 2, 1))
        self.assertEqual(len(complete), 1)
        self.assertEqual(complete[0].sources[0].missing_endpoints, ())
        self.assertIsNone(complete[0].saved_charge)
        self.save(self.a, '2026-01')
        with self.store.transaction() as conn:
            self.assertEqual(pending_terminal_settlements(conn, self.a, 'a', date(2026, 2, 1)), ())

    def test_shared_unsaved_endpoint_financial_lock_is_by_channel_and_active_payment(self):
        stream = 'shared-registers'
        self.meters.create_stream(MeasurementStream(stream, self.a, (
            MeasurementChannel('main', 'main', 'м³'),
            MeasurementChannel('other', 'other', 'м³'),
        )))
        self.add_service(self.a, stream, 'Supply')
        supplier = self.plan.supplier_id
        assert supplier is not None
        external = self.store.create_supplier_account(self.a, supplier, 'Shared consumer')
        account = self.store.create_account(self.a, 'Shared consumer', external.supplier_account_id)
        self.store.create_service(self.a, 'water', 'Drainage', '2026-01', account.account_id, self.plan.plan_id,
                                  bindings=(('supply', stream, 'main'), ('drainage', stream, 'main')))
        initial = self.meters.meters.install(stream, 'shared-open', '2026-01', (
            ChannelValue('main', Decimal(100)), ChannelValue('other', Decimal(200)),
        ), expected_revision=0)
        ledger = HouseholdLedger(self.store, self.a)
        paid = ledger.append_account_payment(account.account_id, '2026-01', Decimal(1), '2026-02-01')

        def save(snapshot, *values):
            return self.save_reading(stream, 'shared-open', MonthlyReading('2026-01', values),
                                     expected_revision=snapshot.revision)

        main = ChannelValue('main', Decimal(110))
        other = ChannelValue('other', Decimal(210))
        first = save(initial, main)
        complete = save(first, main, other)
        changed = ChannelValue('main', Decimal(111))
        for values in ((changed, other), (other,)):
            with self.assertRaisesRegex(HouseholdError, 'чинну оплату'):
                save(complete, *values)
            self.assertEqual(complete, self.meters.meters.load_stream(stream))
        independent = save(complete, main, ChannelValue('other', Decimal(212)))
        ledger.reverse_payment(account.account_id, paid, 'Fixture reversal')
        updated = save(independent, changed, ChannelValue('other', Decimal(212)))
        self.assertEqual(Decimal(111), updated.episodes[0].readings[0].values[0].value)
        naked_store = SQLiteMetering(self.store.connection_factory)
        with self.assertRaisesRegex(MeteringStorageError, 'trusted household workflow'):
            naked_store.save_monthly_reading(stream, 'shared-open', MonthlyReading('2026-01', (changed,)),
                                             expected_revision=updated.revision)
        with self.assertRaisesRegex(MeteringStorageError, 'household meter workflow'):
            naked_store.remove(stream, 'shared-open', '2026-01', (changed, other),
                               expected_revision=updated.revision)
        self.assertEqual(updated, self.meters.meters.load_stream(stream))

    def test_later_frozen_charge_locks_terminal_interval_it_used(self):
        for earlier_reading in (False, True):
            with self.subTest(earlier_reading=earlier_reading):
                if earlier_reading:
                    self.setUp()
                snapshot = self.install(self.a, 'a')
                if earlier_reading:
                    self.save_reading(
                        'a', snapshot.episodes[0].episode_id, MonthlyReading('2026-01', self.values('110')),
                        expected_revision=snapshot.revision,
                    )
                self.save(self.a, '2026-02', '115')
                with self.store.transaction() as conn:
                    result = prepare_terminal_settlement(conn, self.a, self.services[self.a].service_id,
                                                         '2026-01', date(2026, 3, 1))
                assert result is not None
                self.assertEqual(result.covering_month, None if earlier_reading else '2026-02')
                self.assertIs(result.actionable, earlier_reading)

    def test_contiguous_reactivation_retains_episode(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        # Resumption scheduled before D submission leaves no collection gap.
        self.assertEqual((), self.meters.prepare_resume(self.a, disabled.service_id, '2026-02').required_opening_stream_ids)
        self.meters.resume(self.a, disabled.service_id, '2026-02', (), expected_revision=disabled.revision)
        self.save(self.a, '2026-01', '110')
        self.assertEqual(self.save(self.a, '2026-02', '115').charges[0].calculated, Decimal('63'))
        self.assertEqual(len(self.meters.list_streams(self.a)[0].episodes), 1)

    def test_replacement_after_skipped_month_sums_both_episodes(self):
        self.install(self.a, 'a', '90')
        self.save(self.a, '2026-01', '100')
        self.meters = HouseholdMetering(self.store, lambda: date(2026, 4, 15))
        self.meters.commit(self.meters.prepare(self.a, 'a', 'remove'), self.values('120'))
        self.meters.commit(self.meters.prepare(self.a, 'a', 'install'), self.values('3'))
        result = self.save(self.a, '2026-03', '10')
        quantities = {line.component_key: line.quantity for line in result.charges[0].lines}
        self.assertEqual(quantities['supply'], Decimal('27'))
        self.assertEqual(quantities['drainage'], Decimal('27'))
        self.assertEqual(result.charges[0].calculated, Decimal('327'))

    def test_trusted_month_rollover_stale_revision_and_foreign_stream(self):
        prepared = self.meters.prepare(self.a, 'a', 'install')
        later = HouseholdMetering(self.store, lambda: date(2026, 3, 1))
        with self.assertRaises(HouseholdConflictError):
            later.commit(prepared, self.values('100'))
        with self.assertRaises(HouseholdError):
            self.meters.prepare(self.b, 'a', 'install')
        self.meters.commit(prepared, self.values('100'))
        with self.assertRaises(HouseholdError):
            self.meters.commit(prepared, self.values('100'))
        self.save(self.a, '2026-01', '110')
        self.assertEqual(self.meters.prepare(self.a, 'a', 'remove').operation_month, '2026-02')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM metering_activations').fetchone()[0], 0)

    def test_saved_participating_month_protects_endpoint_and_meter_boundary(self):
        snapshot = self.install(self.a, 'a')
        episode = snapshot.episodes[0].episode_id
        snapshot = self.save_reading(
            'a', episode, MonthlyReading('2026-01', self.values('110')), expected_revision=snapshot.revision,
        )
        snapshot = self.save_reading(
            'a', episode, MonthlyReading('2026-02', self.values('120')), expected_revision=snapshot.revision,
        )
        february = self.save(self.a, '2026-02')
        self.assertEqual(Decimal('123'), february.charges[0].calculated)
        with self.assertRaisesRegex(HouseholdError, 'Saved measurement months are immutable'):
            self.save(self.a, '2026-01', '111')
        with self.assertRaisesRegex(HouseholdError, 'Saved measurement months are immutable'):
            self.meters.prepare(self.a, 'a', 'remove')
        self.assertEqual(snapshot, self.meters.list_streams(self.a)[0])
        self.assertEqual(february, self.periods.read(self.a, '2026-02'))

    def test_contiguous_resume_after_saved_D_reopens_same_accounting_episode(self):
        self.install(self.a, 'a')
        final = self.save(self.a, '2026-01', '110')
        original_id = self.meters.list_streams(self.a)[0].episodes[0].episode_id
        disabled = self.disconnect()
        self.assertIsNotNone(self.meters.list_streams(self.a)[0].episodes[0].closing)
        self.assertEqual((), self.meters.prepare_resume(self.a, disabled.service_id, '2026-02').required_opening_stream_ids)
        self.meters.resume(self.a, disabled.service_id, '2026-02', (), expected_revision=disabled.revision)
        self.assertEqual(self.save(self.a, '2026-02', '115').charges[0].calculated, Decimal('63'))
        snapshot = self.meters.list_streams(self.a)[0]
        self.assertEqual(len(snapshot.episodes), 1)
        self.assertEqual(snapshot.episodes[0].episode_id, original_id)
        self.assertEqual(self.periods.read(self.a, '2026-01'), final)

    def test_first_day_provider_switch_retains_closed_account_after_restart(self):
        for save_before_switch in (False, True):
            with self.subTest(save_before_switch=save_before_switch):
                if save_before_switch:
                    self.setUp()
                self.install(self.a, 'a')
                self.save(self.a, '2026-01', '110')
                service = self.services[self.a]
                account = self.accounts[self.a].account_id
                supplier = self.store.create_supplier('Successor').supplier_id
                supplier_account = self.store.create_supplier_account(self.a, supplier, 'successor')
                successor = self.store.create_account(self.a, 'New', supplier_account.supplier_account_id)
                plan = self.store.create_plan('water', 'Successor', supplier, {
                    key: (TariffRateDefinition('2026-03-01', Decimal(1)),)
                    for key in ('supply', 'drainage', 'subscription')
                })
                self.store._desktop_clock = lambda: date(2026, 2, 25)
                old = HouseholdLedger(self.store, self.a)
                original = old.append_payment('2026-01', service.service_id, Decimal(1), '2026-02-24')
                if save_before_switch:
                    self.save(self.a, '2026-02', '120')
                    self.store._desktop_clock = lambda: date(2026, 3, 15)
                assigned = self.store.assign_service(
                    self.a, service.service_id, '2026-03', successor.account_id,
                    plan.plan_id, expected_revision=service.revision,
                )
                if not save_before_switch:
                    self.save(self.a, '2026-02', '120')
                    self.store._desktop_clock = lambda: date(2026, 3, 15)
                final = self.periods.read(self.a, '2026-02')
                self.store.assign_service(
                    self.a, service.service_id, '2026-03', account, self.plan.plan_id,
                    expected_revision=assigned.revision,
                )
                restarted = self._reopen_on_disk()
                restarted._desktop_clock = lambda: date(2026, 4, 12)
                ledger = HouseholdLedger(restarted, self.a)
                with self.assertRaisesRegex(HouseholdError, 'month after closure'):
                    ledger.append_payment('2026-02', service.service_id, Decimal(1), '2026-02-28')
                with self.assertRaisesRegex(HouseholdError, 'month after closure'):
                    ledger.append_account_payment(account, '2026-02', Decimal(1), '2026-02-28')
                ledger.append_payment('2026-02', service.service_id, Decimal(1), '2026-04-12')
                ledger.append_account_payment(account, '2026-04', Decimal(1), '2026-04-12')
                facts = {fact.fact_id: fact for fact in ledger.list_payments(account)}
                self.assertEqual(facts[original].month, '2026-01')
                self.assertEqual(facts[original].paid_date, '2026-02-24')
                self.assertEqual(HouseholdPeriods(restarted).read(self.a, '2026-02'), final)

    def test_superseded_future_boundary_and_rolled_back_closure_allow_historical_payment(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        service = self.services[self.a]
        account = self.accounts[self.a].account_id
        self.store._desktop_clock = lambda: date(2026, 2, 20)
        scheduled = self.disconnect('2026-02')
        current = self.store.set_activity(
            self.a, service.service_id, '2026-03', True, expected_revision=scheduled.revision,
        )
        self.save(self.a, '2026-02', '120')
        self.store._desktop_clock = lambda: date(2026, 4, 12)
        before_commit = self.store._before_commit

        def reject_after_validation(conn):
            before_commit(conn)
            raise HouseholdError('Test rollback')

        with patch.object(self.store, '_before_commit', reject_after_validation):
            with self.assertRaisesRegex(HouseholdError, 'Test rollback'):
                self.disconnect('2026-02', current)

        ledger = HouseholdLedger(self._reopen_on_disk(), self.a, clock=lambda: date(2026, 4, 12))
        ledger.append_payment('2026-02', service.service_id, Decimal(1), '2026-02-28')
        ledger.append_account_payment(account, '2026-02', Decimal(1), '2026-02-28')
        self.assertEqual({fact.month for fact in ledger.list_payments(account)}, {'2026-02'})

    def test_retained_resume_stream_revision_and_workspace_reject(self):
        from application.desktop.household_workflow import DesktopHouseholdWorkflow
        self.install(self.a, 'a')
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        prepared = self.meters.prepare_resume(self.a, disabled.service_id, '2026-03')
        self.conn.execute("UPDATE metering_streams SET revision=revision+1 WHERE stream_id='a'")
        self.conn.commit()
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit_resume(prepared, (('a', self.values('1')),))
        workflow = DesktopHouseholdWorkflow(self.store, self.periods, self.meters)
        workflow.select_household(self.a)
        form = workflow.resume_form(disabled.service_id, '2026-03')
        workflow.select_household(self.b)
        with self.assertRaises(HouseholdConflictError):
            workflow.submit_resume(form, (('a', self.values('1')),))
        self.assertFalse(self.store.resolve_service(self.a, disabled.service_id, '2026-03').activity.active)

    def test_scheduled_resume_needs_opening_before_period_can_save(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        scheduled = self.store.set_activity(self.a, disabled.service_id, '2026-03', True, expected_revision=disabled.revision)
        # An active configuration alone cannot price across the missing gap.
        with self.assertRaises(HouseholdError):
            self.save(self.a, '2026-03')
        self.meters.resume(self.a, scheduled.service_id, '2026-03', (('a', self.values('2')),), expected_revision=scheduled.revision)
        self.assertEqual(self.save(self.a, '2026-03', '7').charges[0].calculated, Decimal('63'))

    def test_scheduled_resume_after_removal_needs_opening(self):
        self.install(self.a, 'a')
        self.meters.commit(self.meters.prepare(self.a, 'a', 'remove'), self.values('110'))
        disabled = self.disconnect()
        scheduled = self.store.set_activity(self.a, disabled.service_id, '2026-03', True, expected_revision=disabled.revision)
        with self.assertRaisesRegex(HouseholdError, 'confirmed resumption opening'):
            self.save(self.a, '2026-04')
        self.meters.resume(self.a, scheduled.service_id, '2026-03', (('a', self.values('2')),), expected_revision=scheduled.revision)
        self.assertEqual(self.save(self.a, '2026-03', '7').charges[0].calculated, Decimal('63'))

    def test_shared_resume_during_absence_needs_no_opening(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        self.store.create_service(
            self.a, 'water', 'Shared after closure', '2026-02', self.accounts[self.a].account_id,
            self.plan.plan_id, bindings=(('supply', 'a', 'main'), ('drainage', 'a', 'main')),
        )
        self.assertEqual((), self.meters.prepare_resume(self.a, disabled.service_id, '2026-03').required_opening_stream_ids)
        self.meters.resume(self.a, disabled.service_id, '2026-03', (), expected_revision=disabled.revision)
        self.assertEqual([None, None], [charge.calculated for charge in self.save(self.a, '2026-03').charges])

    def mixed_resume(self):
        for stream, role in [('n', 'night'), ('c', 'day'), ('d', 'day')]:
            self.meters.create_stream(MeasurementStream(stream, self.a, (MeasurementChannel('main', role, 'кВт·год'),)))
        self.install(self.a, 'a')
        plan = self.store.create_plan('electricity', 'Two channels', rates={key: (TariffRateDefinition('2026-01-01', Decimal('1')),) for key in ('night', 'day')})
        original = self.store.create_service(self.a, 'electricity', 'Mixed', '2026-01', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', 'n', 'main'), ('day', 'c', 'main')))
        other = self.store.create_service(self.a, 'electricity', 'Continuous', '2026-01', self.accounts[self.a].account_id, plan.plan_id, bindings=(('night', 'n', 'main'), ('day', 'd', 'main')))
        for stream in ('n', 'c', 'd'):
            self.install(self.a, stream)
        self.services[self.a] = original
        disabled = self.disconnect()
        self.save(self.a, '2026-01', '110')
        return disabled, other

    def test_projection_mixed_streams_exact_subset_and_rollback(self):
        disabled, _ = self.mixed_resume()
        prepared = self.meters.prepare_resume(self.a, disabled.service_id, '2026-03')
        self.assertEqual(('c', 'n'), tuple(s.stream.stream_id for s in prepared.streams))
        self.assertEqual(('c',), prepared.required_opening_stream_ids)
        before = tuple(self.conn.iterdump())
        for values in [(), (('n', self.values('1')), ('c', self.values('1')))]:
            with self.assertRaises(HouseholdError):
                self.meters.commit_resume(prepared, values)
            self.assertEqual(before, tuple(self.conn.iterdump()))
        continuous = next(s for s in prepared.streams if s.stream.stream_id == 'n')
        self.meters.commit_resume(prepared, (('c', self.values('1')),))
        after = {s.stream.stream_id: s for s in self.meters.list_streams(self.a)}
        self.assertEqual(continuous, after['n'])
        self.assertEqual(2, len(after['c'].episodes))
        self.assertEqual(self.values('1'), after['c'].episodes[-1].opening_values)

    def test_projection_excluded_snapshot_and_other_consumer_freshness(self):
        disabled, other = self.mixed_resume()
        prepared = self.meters.prepare_resume(self.a, disabled.service_id, '2026-03')
        self.conn.execute("UPDATE metering_streams SET revision=revision+1 WHERE stream_id='n'")
        self.conn.commit()
        before = tuple(self.conn.iterdump())
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit_resume(prepared, (('c', self.values('1')),))
        self.assertEqual(before, tuple(self.conn.iterdump()))
        prepared = self.meters.prepare_resume(self.a, disabled.service_id, '2026-03')
        self.store.disconnect_service(self.a, other.service_id, '2026-03', expected_revision=other.revision)
        self.assertEqual(('c',), self.meters.prepare_resume(self.a, disabled.service_id, '2026-03').required_opening_stream_ids)
        before = tuple(self.conn.iterdump())
        with self.assertRaises(HouseholdConflictError):
            self.meters.commit_resume(prepared, (('c', self.values('1')),))
        self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_projection_already_resumed_shared_stream_requires_no_second_opening(self):
        self.install(self.a, 'a')
        other = self.add_service(self.a, 'a', 'Other dormant')
        disabled = self.disconnect()
        other = self.store.disconnect_service(self.a, other.service_id, '2026-01', expected_revision=other.revision)
        self.save(self.a, '2026-01', '110')
        self.meters.resume(self.a, disabled.service_id, '2026-03', (('a', self.values('4')),), expected_revision=disabled.revision)
        prepared = self.meters.prepare_resume(self.a, other.service_id, '2026-03')
        self.assertEqual(('a',), tuple(s.stream.stream_id for s in prepared.streams))
        self.assertEqual((), prepared.required_opening_stream_ids)
        self.meters.commit_resume(prepared, ())
        self.assertEqual(2, len(self.meters.list_streams(self.a)[0].episodes))
