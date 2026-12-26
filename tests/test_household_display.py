"""Formatting contracts independent of toolkit widgets and persistence."""
import unittest
from decimal import Decimal

from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdPlan, preset_structure_signature
from core.metering import MeasurementChannel, MeasurementStream
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import (
    channel_labels,
    stream_label,
    tariff_schedule,
)


class HouseholdDisplayTests(unittest.TestCase):
    def test_equal_channels_are_numbered_and_unknown_roles_do_not_leak_ids(self):
        stream = MeasurementStream('private-stream', 'private-home', (
            MeasurementChannel('first', 'main', 'м³'),
            MeasurementChannel('second', 'main', 'м³'),
            MeasurementChannel('third', 'private-role', 'л'),
        ))
        self.assertEqual({'first': 'Основний (м³) №1', 'second': 'Основний (м³) №2', 'third': 'Канал (л)'}, channel_labels(stream))
        self.assertEqual('Потік №3 · Основний (м³) №1, Основний (м³) №2, Канал (л)', stream_label(stream, 3))

    def test_tariff_schedule_preserves_zero_unset_precision_and_every_date(self):
        plan = HouseholdPlan('private-plan', 'Water', preset_structure_signature(BUILT_IN_PRESETS.get('water')), (
            TariffComponentDefinition('supply', 'Вода', ChargeKind.METERED, channel_key='main', rates=(
                TariffRateDefinition('2025-01-01', Decimal('1.23450')),
                TariffRateDefinition('2026-01-01', Decimal('0')),
                TariffRateDefinition('2027-01-01', None))),
            TariffComponentDefinition('subscription', 'Абонплата', ChargeKind.FIXED),
            TariffComponentDefinition('quantity', 'Обсяг', ChargeKind.QUANTITY, 'м³', rates=(TariffRateDefinition('2028-01-01', Decimal('7.8900')),)),
        ))
        self.assertEqual('Вода: 2025-01-01: 1.23450 грн/м³; 2026-01-01: 0 грн/м³; 2027-01-01: не задано грн/м³\n'
            'Абонплата: не задано (грн/місяць)\nОбсяг: 2028-01-01: 7.8900 грн/м³', tariff_schedule(plan))
