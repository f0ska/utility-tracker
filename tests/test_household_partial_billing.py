"""Regression coverage for charges after partial household submissions."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import db_utility_configuration as configuration
from adapters.household_tariffs import HouseholdTariffs
from application.desktop.household_contract import SharedRateEdit
from application.desktop.household_workflow import DesktopHouseholdWorkflow
from application.household_storage import HouseholdStreamInput
from core.catalog import TariffRateDefinition
from core.households import HouseholdError
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
from core.period_workflow import PeriodCalculationError, UtilityPeriodInput
from tests.household_records import create_stream
from tests.legacy_services import create_preset_service
from tests.test_household_periods import HouseholdFixture


class HouseholdPartialBillingTests(HouseholdFixture):
    def electricity(self):
        home = self.store.create_household('Partial billing').household_id
        account = self.store.create_account(home, 'Electricity')
        stream = 'electricity'
        zones = ('day', 'night')
        create_stream(self.meters, MeasurementStream(stream, home, tuple(
            MeasurementChannel(zone, zone, 'кВт·год') for zone in zones
        )))
        plan = self.store.create_plan('electricity', 'Electricity', rates={
            zone: (TariffRateDefinition('2026-01-01', Decimal(1)),) for zone in zones
        })
        service = create_preset_service(
            self.store, home, 'electricity', 'Electricity', '2026-01', account.account_id, plan.plan_id,
            bindings=tuple((zone, stream, zone) for zone in zones),
        )
        installed = self.meters.commit(self.meters.prepare(home, stream, 'install'), tuple(
            ChannelValue(zone, Decimal(0)) for zone in zones
        ))
        episode, = installed.episodes
        return home, account.account_id, service.service_id, episode.episode_id

    @staticmethod
    def endpoint(episode, **values):
        return HouseholdStreamInput('electricity', episode, tuple(
            ChannelValue(zone, Decimal(value)) for zone, value in values.items()
        ))

    def test_legacy_quantity_service_allows_unrelated_electricity_charge(self):
        home, account, service, episode = self.electricity()
        legacy = self.store.create_plan('gas_dist', 'Historic')
        self.conn.execute(
            "INSERT INTO household_services(service_id,household_id,preset_key,preset_version,title) "
            "VALUES ('legacy',?,'gas_dist',1,'Gas distribution')", (home,),
        )
        self.conn.execute(
            "INSERT INTO household_assignments(household_id,service_id,effective_month,account_id,plan_id) "
            "VALUES (?,'legacy','2026-01',?,?)", (home, account, legacy.plan_id),
        )
        self.conn.execute("INSERT INTO household_activity VALUES (?,'legacy','2026-01',1,0)", (home,))
        configuration.sync_service(self.conn, home, 'legacy')
        self.conn.commit()
        editor = self.period_editor(home, '2026-01')
        endpoint = self.endpoint(episode, day=10, night=10)

        with self.assertRaisesRegex(HouseholdError, 'quantity plan'):
            self.save_period(editor, (UtilityPeriodInput('legacy'),), (endpoint,))
        result = self.save_period(editor, (), (endpoint,))
        self.assertTrue(result.partial)
        self.assertEqual([(service, Decimal(20))], [(c.service_id, c.calculated) for c in result.charges])

    def test_future_fixed_rate_allows_unrelated_electricity_charge(self):
        home, account, service, episode = self.electricity()
        plan = self.store.create_plan('garbage', 'Waste', rates={
            'monthly': (TariffRateDefinition('2026-01-15', Decimal(47)),),
        })
        fixed = create_preset_service(self.store, home, 'garbage', 'Waste', '2026-01', account, plan.plan_id)
        editor = self.period_editor(home, '2026-01')
        endpoint = self.endpoint(episode, day=10, night=10)

        with self.assertRaisesRegex(PeriodCalculationError, 'No tariff'):
            self.save_period(editor, (UtilityPeriodInput(fixed.service_id),), (endpoint,))
        result = self.save_period(editor, (), (endpoint,))
        self.assertTrue(result.partial)
        self.assertEqual([(service, Decimal(20))], [(c.service_id, c.calculated) for c in result.charges])
        with self.assertRaisesRegex(HouseholdError, 'No eligible readings'):
            self.save_period(self.period_editor(home, '2026-01'), ())

    def test_unavailable_shared_meter_rate_leaves_only_its_consumer_pending(self):
        home, account, service, episode = self.electricity()
        plan = self.store.create_plan('electricity', 'Unavailable mid-month', rates={
            'day': (TariffRateDefinition('2026-01-01', Decimal(2)), TariffRateDefinition('2026-01-15', None)),
            'night': (TariffRateDefinition('2026-01-01', Decimal(2)),),
        })
        pending = create_preset_service(
            self.store, home, 'electricity', 'Pending', '2026-01', account, plan.plan_id,
            bindings=(('day', 'electricity', 'day'), ('night', 'electricity', 'night')),
        )
        editor = self.period_editor(home, '2026-01')
        endpoint = self.endpoint(episode, day=10, night=10)
        with self.assertRaisesRegex(PeriodCalculationError, 'Tariff is unavailable'):
            self.save_period(editor, (UtilityPeriodInput(pending.service_id),), (endpoint,))
        self.assertEqual(editor, self.period_editor(home, '2026-01'))

        partial = self.save_period(editor, (), (endpoint,))
        self.assertTrue(partial.partial)
        charge, = partial.charges
        self.assertEqual((service, Decimal(20)), (charge.service_id, charge.calculated))

        tariffs = HouseholdTariffs(self.store, lambda: date(2026, 2, 15))
        selection = DesktopHouseholdWorkflow(self.store)
        context = selection.select_household(home)
        edits = (SharedRateEdit('day', '2026-01-15', Decimal(2)),)
        preview = tariffs.preview(context, plan.plan_id, plan.revision, edits)
        tariffs.confirm(context, preview.token)
        complete = self.save_period(self.period_editor(home, '2026-01'), ())
        self.assertFalse(complete.partial)
        self.assertIn(charge, complete.charges)
        self.assertEqual({service: Decimal(20), pending.service_id: Decimal(40)},
                         {c.service_id: c.calculated for c in complete.charges})

    def test_terminal_charge_uses_last_billed_reading_after_partial_month(self):
        home, _, service, episode = self.electricity()
        january = self.period_editor(home, '2026-01')
        self.save_period(january, (), (self.endpoint(episode, day=100, night=100),))
        february = self.period_editor(home, '2026-02')
        partial = self.save_period(february, (), (self.endpoint(episode, day=120),))
        self.assertEqual((), partial.charges)

        day = date(2026, 3, 20)
        with patch.object(self.store, '_desktop_clock', lambda: day):
            terminal = self.periods.prepare_terminal(home, service, day, resource_stop=True)
            self.periods.commit_terminal(terminal, (self.endpoint(episode, day=130, night=130),))
        charge, = self.periods.read(home, '2026-03').charges
        self.assertEqual(Decimal(60), charge.calculated)
