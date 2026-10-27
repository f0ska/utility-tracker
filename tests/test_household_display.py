"""Formatting contracts independent of toolkit widgets and persistence."""
import unittest
from decimal import Decimal

from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdPlan, preset_structure_signature
from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
)
from core.metering_records import StreamSnapshot
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import (
    channel_labels,
    episode_history,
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

    def test_history_keeps_exact_months_values_and_units(self):
        stream = MeasurementStream('private-stream', 'private-home', (MeasurementChannel('private-channel', 'day', 'кВт·год'),))
        first = MeterEpisode('private-first', stream.stream_id, MeterBoundary('2026-01', 0),
            (ChannelValue('private-channel', Decimal('1.2300')),), MeterBoundary('2026-02', 0),
            (ChannelValue('private-channel', Decimal('2.3400')),))
        second = MeterEpisode('private-second', stream.stream_id, MeterBoundary('2026-03', 0),
            (ChannelValue('private-channel', Decimal('0')),))
        snapshot = StreamSnapshot(stream, (first, second), 2)
        self.assertEqual('Епізод №1: 2026-01 (День (кВт·год): 1.2300) → 2026-02 (День (кВт·год): 2.3400)\n'
            'Епізод №2: 2026-03 (День (кВт·год): 0) → відкритий', episode_history(snapshot))
        self.assertEqual('', episode_history(StreamSnapshot(stream, (), 0)))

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
