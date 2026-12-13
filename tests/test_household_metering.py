"""Literal lifecycle and replacement outcomes, independent of pricing helpers."""
from datetime import date
from decimal import Decimal

from adapters.household_metering import HouseholdMetering
from application.household_storage import HouseholdStreamInput
from core.catalog import TariffRateDefinition
from core.households import HouseholdConflictError, HouseholdError
from core.metering import (
    MeasurementChannel,
    MeasurementStream,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.period_workflow import UtilityPeriodInput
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

    def test_contiguous_reactivation_retains_episode(self):
        self.install(self.a, 'a')
        disabled = self.disconnect()
        # Resumption scheduled before D submission leaves no collection gap.
        self.assertEqual((), self.meters.prepare_resume(self.a, disabled.service_id, '2026-02').required_opening_stream_ids)
        self.meters.resume(self.a, disabled.service_id, '2026-02', (), expected_revision=disabled.revision)
        self.save(self.a, '2026-01', '110')
        self.assertEqual(self.save(self.a, '2026-02', '115').charges[0].calculated, Decimal('63'))
        self.assertEqual(len(self.meters.list_streams(self.a)[0].episodes), 1)

    def test_replacement_same_month_quantity_is_27(self):
        self.install(self.a, 'a', '100')
        self.meters.commit(self.meters.prepare(self.a, 'a', 'remove'), self.values('120'))
        self.meters.commit(self.meters.prepare(self.a, 'a', 'install'), self.values('3'))
        result = self.save(self.a, '2026-01', '10')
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

    def test_explicit_missing_previous_endpoint_and_no_cross_gap_arithmetic(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        editor = self.periods.editor(self.a, '2026-03')
        episode = editor.streams[0].episodes[0].episode_id
        result = self.periods.save(editor, (UtilityPeriodInput(self.services[self.a].service_id),),
                                   (HouseholdStreamInput('a', episode, self.values('115'), '2026-02'), HouseholdStreamInput('a', episode, self.values('120'))))
        self.assertEqual(result.charges[0].calculated, Decimal('63'))
        snapshot = self.meters.list_streams(self.a)[0]
        self.assertEqual(calculate_monthly_consumption(snapshot.stream, snapshot.episodes, '2026-03').channels[0].quantity, Decimal('5'))


    def test_saved_participating_month_protects_endpoint_and_meter_boundary(self):
        snapshot = self.install(self.a, 'a')
        episode = snapshot.episodes[0].episode_id
        snapshot = self.meters.meters.save_monthly_reading(
            'a', episode, MonthlyReading('2026-01', self.values('110')), expected_revision=snapshot.revision,
        )
        snapshot = self.meters.meters.save_monthly_reading(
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
