import unittest
from dataclasses import FrozenInstanceError, replace

from core.catalog import ChargeKind, TariffComponentDefinition
from core.households import (
    HouseholdComponentBinding,
    HouseholdContext,
    HouseholdError,
    HouseholdPlan,
    HouseholdService,
    ServiceActivity,
    ServiceAssignment,
    assert_plan_compatible,
    next_month,
    preset_structure_signature,
    resolve_effective,
    resolve_service,
    validate_month,
)
from core.service_presets import BUILT_IN_PRESETS


class HouseholdDomainTests(unittest.TestCase):
    def test_meter_matching_uses_exact_service_and_every_distinct_zone(self):
        from core.households import (
            MeterCapability,
            MeterGroup,
            PhysicalMeter,
            match_meter_group,
        )

        first = MeterCapability('stream', 'id-a', 'physical')
        second = MeterCapability('stream', 'id-b', 'physical')
        third = MeterCapability('stream', 'id-c', 'physical')
        channels = (('1', first), ('2', second))
        group = MeterGroup('opaque', 'group', (
            ('a', 'group:2', '2', 'tariff'), ('b', 'group:1', '1', 'other'),
            ('c', 'group:2', '2', 'tariff'),
        ))
        self.assertEqual(match_meter_group(group, PhysicalMeter('meter', 'opaque', channels)),
                         (second, first, second))
        for service, registers in (
            ('different', channels), ('opaque', channels[:1]), ('opaque', (*channels, ('3', third))),
        ):
            self.assertIsNone(match_meter_group(group, PhysicalMeter('meter', service, registers)))

    def test_real_calendar_months_and_context(self):
        for month in ('0000-01', '2026-13', '2026-00', '2026-1', '10000-01'):
            with self.assertRaises(HouseholdError):
                validate_month(month)
        self.assertEqual(next_month('2026-12'), '2027-01')
        with self.assertRaises(HouseholdError):
            next_month('9999-12')
        context = HouseholdContext('household', 'home', 2)
        with self.assertRaises(FrozenInstanceError):
            setattr(context, 'household_id', 'other')
        with self.assertRaises(HouseholdError):
            HouseholdContext('neutral', 'home', 0)

    def test_month_resolution_and_foreign_or_contradictory_history(self):
        initial = ServiceActivity('home', 'water', '2026-06', True)
        disabled = ServiceActivity('home', 'water', '2026-08', False)
        resumed = ServiceActivity('home', 'water', '2026-10', True)
        events = (resumed, initial, disabled)
        self.assertEqual(resolve_effective(events, 'home', 'water', '2026-07'), initial)
        self.assertEqual(resolve_effective(events, 'home', 'water', '2026-09'), disabled)
        self.assertEqual(resolve_effective(events, 'home', 'water', '2026-10'), resumed)
        for invalid in ((initial, initial), (replace(initial, household_id='other'),)):
            with self.assertRaises(HouseholdError):
                resolve_effective(invalid, 'home', 'water', '2026-07')
        with self.assertRaises(HouseholdError):
            resolve_effective(events, 'home', 'water', '2026-05')

    def test_exact_plan_and_instance_binding_compatibility(self):
        preset = BUILT_IN_PRESETS.get('water')
        plan = HouseholdPlan('p', 'Water', preset_structure_signature(preset), tuple(TariffComponentDefinition(c.key,c.title,ChargeKind(c.charge_kind),c.unit,c.channel_key) for c in preset.components))
        service = HouseholdService('hot', 'home', 'water', 1, 'Hot water')
        assignment = ServiceAssignment('home','hot','2026-06','account','p')
        activity = ServiceActivity('home','hot','2026-06',True)
        bindings = tuple(HouseholdComponentBinding('home','hot',key,'stream','main') for key in ('supply','drainage'))
        resolved = resolve_service(service,'2026-07',(assignment,),(activity,),plan,bindings,preset)
        self.assertEqual(resolved.service.service_id, 'hot')
        self.assertEqual(resolved.assignment.account_id, 'account')
        with self.assertRaises(HouseholdError):
            assert_plan_compatible(preset, replace(plan, components=plan.components[:-1]))
        with self.assertRaises(HouseholdError):
            resolve_service(service,'2026-07',(assignment,),(activity,),plan,bindings[:1],preset)
