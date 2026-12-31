"""Completed-month collection prompts explain endpoints without altering history."""
from datetime import datetime
from unittest.mock import patch

from adapters.household_periods import HouseholdPeriodReader
from core.metering import MeasurementChannel, MeasurementStream, MonthlyReading
from core.reminders import ReminderKind
from tests.household_records import create_stream
from tests.legacy_services import (
    OfferedService,
    create_offered_plan,
    create_offered_service,
    create_provider_offering,
    create_service_type,
)
from tests.test_household_periods import HouseholdFixture


def multi_stream_fixture(case):
    case.install(case.a, 'a')
    case.save(case.a, '2026-01', '110')
    snapshot = case.meters.owned(case.conn, case.a, 'a')
    case.save_reading('a', snapshot.episodes[0].episode_id,
        MonthlyReading('2026-02', case.values('120')), expected_revision=snapshot.revision)
    for stream in ('second', 'third', 'complete', 'inactive'):
        create_stream(case.meters, MeasurementStream(stream, case.a, (MeasurementChannel('main', 'main', 'м³'),)))
    case.add_service(case.a, 'second', 'Second')
    case.add_service(case.a, 'third', 'Third')
    case.add_service(case.a, 'a', 'Shared')
    from decimal import Decimal

    from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
    from core.households import MeasurementBinding, MeterCapability
    from core.service_catalogue import (
        ProviderOffering,
        ServiceType,
        TariffMeasurementRole,
        TariffPlan,
    )
    provider = case.conn.execute('SELECT supplier_id FROM metering_supplier_accounts WHERE supplier_account_id=?',
        (case.accounts[case.a].supplier_account_id,)).fetchone()[0]
    create_service_type(case.store, ServiceType('combined-type', 'Combined', 'volume'))
    create_provider_offering(case.store, ProviderOffering('combined-offer', provider, 'combined-type'))
    component = TariffComponentDefinition('sum', 'Sum', ChargeKind.METERED, 'м³', 'sum',
        (TariffRateDefinition('2026-01-01', Decimal('1')),))
    create_offered_plan(case.store, TariffPlan('combined-plan', 'combined-offer', 'Combined',
        (component,), (TariffMeasurementRole('sum', 'Sum', 'м³'),)))
    binding = MeasurementBinding('prepared', 'sum', 'sum', '2026-02',
        tuple(MeterCapability(stream, 'main', 'м³') for stream in ('a', 'second')), 'SUM')
    create_offered_service(case.store, OfferedService(case.a, 'combined-type', 'combined-offer',
        'combined-plan', case.accounts[case.a].account_id, '2026-02', 'Combined', (binding,)))
    case.add_service(case.a, 'second', 'Same')
    case.add_service(case.a, 'third', 'Same')
    case.add_service(case.a, 'complete', 'Complete')
    inactive = case.add_service(case.a, 'inactive', 'Inactive')
    for stream in ('second', 'third', 'complete', 'inactive'):
        snapshot = case.install(case.a, stream)
        if stream == 'complete':
            for month, value in (('2026-02', '110'), ('2026-03', '120')):
                snapshot = case.save_reading(stream, snapshot.episodes[0].episode_id,
                    MonthlyReading(month, case.values(value)), expected_revision=snapshot.revision)
    case.store.set_activity(case.a, inactive.service_id, '2026-03', False, expected_revision=inactive.revision)
    case.install(case.b, 'b')
    return ('Water: потрібні показники за 2026-03\n'
        'Second: потрібні показники за 2026-03\n'
        'Third: потрібні показники за 2026-03\n'
        'Shared: потрібні показники за 2026-03\n'
        'Combined: потрібні показники за 2026-03\n'
        'Same: потрібні показники за 2026-03\n'
        'Same: потрібні показники за 2026-03')


class HouseholdReminderTests(HouseholdFixture):
    def reminders(self, month='2026-03'):
        today = datetime.fromisoformat(month + '-21')
        with patch.object(self.store, '_desktop_clock', lambda: today):
            return HouseholdPeriodReader(self.periods, self.a).get_reminders(today)

    def assert_explanation(self, reminders, *months, titles=('Water',)):
        self.assertEqual(1, len(reminders))
        reminder = reminders[0]
        self.assertEqual(ReminderKind.READINGS_MISSING, reminder.kind)
        self.assertEqual('Потрібні показники', reminder.title)
        for title in titles:
            self.assertEqual(1, reminder.message.count(title))
        for month in months:
            self.assertIn(month, reminder.message)
        self.assertNotEqual('a', reminder.message)

    def test_multi_stream_consumer_associations_and_read_only(self):
        expected = multi_stream_fixture(self)
        self.reminders('2026-04')
        before = tuple(self.conn.iterdump())
        for _ in range(2):
            reminders = self.reminders('2026-04')
            self.assertEqual(1, len(reminders))
            self.assertEqual(ReminderKind.READINGS_MISSING, reminders[0].kind)
            self.assertCountEqual(expected.split('\n'), reminders[0].message.split('\n'))
            self.assertEqual(before, tuple(self.conn.iterdump()))

    def test_saved_january_does_not_suppress_missing_february(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        before = self.periods.read(self.a, '2026-01')
        self.assert_explanation(self.reminders(), '2026-02')
        self.assertEqual(before, self.periods.read(self.a, '2026-01'))

    def test_skipped_month_does_not_request_historical_reading(self):
        self.install(self.a, 'a')
        reminders = self.reminders('2026-04')
        self.assert_explanation(reminders, '2026-03')
        self.assertNotIn('2026-02', reminders[0].message)

    def test_absent_meter_has_no_reading_prompt(self):
        self.assertEqual((), self.reminders())

    def test_inactive_only_consumer_has_no_reading_prompt(self):
        self.install(self.a, 'a')
        service = self.services[self.a]
        self.store.set_activity(self.a, service.service_id, '2026-02', False, expected_revision=service.revision)
        self.assertEqual((), self.reminders())

    def test_shared_stream_names_each_active_consumer_once(self):
        self.install(self.a, 'a')
        self.add_service(self.a, 'a', 'Hot water')
        inactive = self.add_service(self.a, 'a', 'Inactive consumer')
        self.store.set_activity(self.a, inactive.service_id, '2026-02', False, expected_revision=inactive.revision)
        reminders = self.reminders()
        self.assert_explanation(reminders, '2026-02', titles=('Water', 'Hot water'))
        self.assertNotIn('Inactive consumer', reminders[0].message)

    def test_saved_due_month_suppresses_prompt(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        self.save(self.a, '2026-02', '120')
        self.assertEqual((), self.reminders())

    def test_complete_unsaved_endpoints_need_no_prompt(self):
        snapshot = self.install(self.a, 'a')
        episode = snapshot.episodes[0].episode_id
        for month, value in (('2026-01', '110'), ('2026-02', '120')):
            snapshot = self.save_reading('a', episode, MonthlyReading(month, self.values(value)), expected_revision=snapshot.revision)
        self.assertEqual((), self.reminders())
        self.assertEqual((), HouseholdPeriodReader(self.periods, self.a).list_periods())

    def test_month_boundaries_request_only_the_open_month_and_retain_it(self):
        self.install(self.a, 'a')
        reader = HouseholdPeriodReader(self.periods, self.a)

        def business_records():
            return tuple(line for line in self.conn.iterdump()
                         if not line.startswith('INSERT INTO "household_reporting_openings"'))

        before = business_records()
        for today, due_month, preceding_month in (
            ('2026-10-27', '2026-09', '2026-08'),
            ('2026-10-31', '2026-09', '2026-08'),
            ('2026-11-01', '2026-10', '2026-09'),
            ('2027-01-01', '2026-12', '2026-11'),
        ):
            with self.subTest(today=today):
                now = datetime.fromisoformat(today)
                with patch.object(self.store, '_desktop_clock', lambda: now):
                    reminders = reader.get_reminders(now)
                self.assert_explanation(reminders, due_month)
                self.assertNotIn(preceding_month, reminders[0].message)
                self.assertNotIn(today[:7], reminders[0].message)
                retained_month, = self.conn.execute(
                    'SELECT month FROM household_reporting_openings WHERE household_id=?', (self.a,),
                ).fetchone()
                self.assertEqual(due_month, retained_month)
                self.assertEqual(before, business_records())
