"""Formatting contracts independent of toolkit widgets and persistence."""
import unittest

from core.metering import MeasurementChannel, MeasurementStream
from presentation.household_display import (
    channel_labels,
    distinct_labels,
)


class HouseholdDisplayTests(unittest.TestCase):
    def test_equal_channels_are_numbered_and_unknown_roles_do_not_leak_ids(self):
        stream = MeasurementStream('private-stream', 'private-home', (
            MeasurementChannel('first', 'main', 'м³'),
            MeasurementChannel('second', 'main', 'м³'),
            MeasurementChannel('third', 'private-role', 'л'),
        ))
        self.assertEqual({'first': 'Основний (м³) №1', 'second': 'Основний (м³) №2', 'third': 'Канал (л)'}, channel_labels(stream))

    def test_generated_names_leave_out_the_real_ones(self):
        for names, shown in (
            (('Вода', 'Вода №1', 'Вода'), ['Вода №2', 'Вода №1', 'Вода №3']),
            (('Вода', 'Вода', 'Вода №1', 'Вода №1'), ['Вода №2', 'Вода №3', 'Вода №1 №1', 'Вода №1 №2']),
            (('Вода', 'Газ'), ['Вода', 'Газ']),
        ):
            with self.subTest(names=names):
                self.assertEqual(shown, list(distinct_labels(list(enumerate(names))).values()))
