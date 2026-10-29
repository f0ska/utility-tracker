"""Completed-month collection prompts explain endpoints without altering history."""
from datetime import datetime

from adapters.household_periods import HouseholdPeriodReader
from core.metering import MonthlyReading
from core.reminders import ReminderKind
from tests.test_household_periods import HouseholdFixture


class HouseholdReminderTests(HouseholdFixture):
    def reminders(self, month='2026-03'):
        return HouseholdPeriodReader(self.periods, self.a).get_reminders(datetime.fromisoformat(month + '-21'))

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

    def test_saved_january_does_not_suppress_missing_february(self):
        self.install(self.a, 'a')
        self.save(self.a, '2026-01', '110')
        before = self.periods.read(self.a, '2026-01')
        self.assert_explanation(self.reminders(), '2026-02')
        self.assertEqual(before, self.periods.read(self.a, '2026-01'))

    def test_missing_previous_baseline_names_both_endpoint_months(self):
        self.install(self.a, 'a')
        self.assert_explanation(self.reminders('2026-04'), '2026-02', '2026-03')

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
            snapshot = self.meters.meters.save_monthly_reading('a', episode, MonthlyReading(month, self.values(value)), expected_revision=snapshot.revision)
        self.assertEqual((), self.reminders())
        self.assertEqual((), HouseholdPeriodReader(self.periods, self.a).list_periods())

    def test_month_boundaries_request_only_the_previous_month_without_writes(self):
        self.install(self.a, 'a')
        reader = HouseholdPeriodReader(self.periods, self.a)
        before = tuple(self.conn.iterdump())
        for today, due_month, preceding_month in (
            ('2026-10-27', '2026-09', '2026-08'),
            ('2026-10-31', '2026-09', '2026-08'),
            ('2026-11-01', '2026-10', '2026-09'),
            ('2027-01-01', '2026-12', '2026-11'),
        ):
            with self.subTest(today=today):
                reminders = reader.get_reminders(datetime.fromisoformat(today))
                self.assert_explanation(reminders, preceding_month, due_month)
                self.assertNotIn(today[:7], reminders[0].message)
                self.assertEqual(before, tuple(self.conn.iterdump()))
