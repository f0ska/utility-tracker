import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
    MeteringError,
    MonthlyReading,
    calculate_monthly_consumption,
)


def values(**entries: str) -> tuple[ChannelValue, ...]:
    return tuple(ChannelValue(key, Decimal(value)) for key, value in entries.items())


def episode(
    name: str, start: str, end: str | None = None, sequence: int = 0
) -> MeterEpisode:
    return MeterEpisode(
        name,
        "water",
        MeterBoundary("2026-06", sequence),
        values(total=start),
        None if end is None else MeterBoundary("2026-06", sequence + 1),
        None if end is None else values(total=end),
    )


class MonthlyMeteringTests(unittest.TestCase):
    stream = MeasurementStream(
        "water", "home", (MeasurementChannel("total", "water", "m3"),)
    )

    def calculate(self, *episodes: MeterEpisode, month: str = "2026-06"):
        return calculate_monthly_consumption(self.stream, episodes, month)

    def test_replacements_and_return_use_fresh_openings_regardless_of_input_order(self):
        old = episode("old", "1000", "1012")
        temporary = episode("temporary", "50", "57", 2)
        returned = replace(
            episode("returned", "1015", sequence=4),
            readings=(MonthlyReading("2026-06", values(total="1023")),),
        )
        result = self.calculate(returned, temporary, old)
        self.assertEqual(result.channels[0].quantity, Decimal("27"))
        self.assertEqual(result.active_episode_id, "returned")
        self.assertEqual(result, self.calculate(old, temporary, returned))

    def test_closed_same_month_and_absent_later_month(self):
        closed = episode("old", "1000", "1012")
        june = self.calculate(closed)
        self.assertEqual(june.channels[0].quantity, Decimal("12"))
        self.assertIsNone(june.active_episode_id)
        for month in ("2026-05", "2026-07"):
            result = self.calculate(closed, month=month)
            self.assertEqual(result.channels[0].quantity, Decimal("0"))
            self.assertEqual(result.missing_endpoints, ())
            self.assertIsNone(result.active_episode_id)

    def test_continuous_months_and_measured_zero(self):
        meter = replace(
            episode("continuous", "10"),
            readings=(
                MonthlyReading("2026-06", values(total="15")),
                MonthlyReading("2026-07", values(total="15")),
                MonthlyReading("2026-08", values(total="19")),
            ),
        )
        for month, expected in (("2026-06", "5"), ("2026-07", "0"), ("2026-08", "4")):
            self.assertEqual(
                self.calculate(meter, month=month).channels[0].quantity,
                Decimal(expected),
            )

    def test_missing_immediate_baseline_does_not_use_older_reading(self):
        meter = replace(
            episode("continuous", "10"),
            readings=(
                MonthlyReading("2026-06", values(total="15")),
                MonthlyReading("2026-08", values(total="19")),
            ),
        )
        result = self.calculate(meter, month="2026-08")
        self.assertIsNone(result.channels[0].quantity)
        self.assertEqual(result.channels[0].known_subtotal, Decimal("0"))
        self.assertEqual(
            [(m.month, m.kind) for m in result.missing_endpoints],
            [("2026-07", "previous_month")],
        )

    def test_household_reporting_gaps_use_independent_channel_baselines(self):
        stream = MeasurementStream("power", "home", (
            MeasurementChannel("day", "day", "kWh"),
            MeasurementChannel("night", "night", "kWh"),
        ))
        meter = MeterEpisode(
            "meter", "power", MeterBoundary("2026-01", 0), values(day="80", night="20"),
            readings=(
                MonthlyReading("2026-02", values(day="100")),
                MonthlyReading("2026-04", values(day="250", night="75")),
                MonthlyReading("2026-07", values(day="270", night="90")),
            ),
        )
        for month, expected in (("2026-04", ("150", "55")), ("2026-07", ("20", "15"))):
            with self.subTest(month=month):
                result = calculate_monthly_consumption(stream, (meter,), month, allow_reporting_gaps=True)
                self.assertEqual(tuple(map(Decimal, expected)), tuple(c.quantity for c in result.channels))
                self.assertEqual((), result.missing_endpoints)

    def test_missing_current_is_distinct_from_absence(self):
        result = self.calculate(episode("active", "10"))
        self.assertEqual(result.active_episode_id, "active")
        self.assertIsNone(result.channels[0].quantity)
        self.assertEqual(result.missing_endpoints[0].kind, "current_month")

    def test_partial_day_night_preserves_complete_channel_and_closed_subtotal(self):
        stream = MeasurementStream(
            "power",
            "home",
            (
                MeasurementChannel("day", "day", "kWh"),
                MeasurementChannel("night", "night", "kWh"),
            ),
        )
        old = MeterEpisode(
            "old",
            "power",
            MeterBoundary("2026-06", 0),
            values(day="100", night="50"),
            MeterBoundary("2026-06", 1),
            values(day="110", night="54"),
        )
        new = MeterEpisode(
            "new",
            "power",
            MeterBoundary("2026-06", 2),
            values(night="2", day="5"),
            readings=(MonthlyReading("2026-06", values(day="8")),),
        )
        result = calculate_monthly_consumption(stream, (new, old), "2026-06")
        self.assertEqual(result.channels[0].quantity, Decimal("13"))
        self.assertEqual(result.channels[1].known_subtotal, Decimal("4"))
        self.assertIsNone(result.channels[1].quantity)
        self.assertEqual(
            [(m.episode_id, m.channel_id) for m in result.missing_endpoints],
            [("new", "night")],
        )

    def test_cross_month_removal_and_gap(self):
        old = replace(
            episode("old", "10"),
            closing=MeterBoundary("2026-08", 0),
            closing_values=values(total="25"),
            readings=(
                MonthlyReading("2026-06", values(total="15")),
                MonthlyReading("2026-07", values(total="20")),
            ),
        )
        new = replace(episode("new", "100"), opening=MeterBoundary("2026-10", 0))
        self.assertEqual(
            self.calculate(old, new, month="2026-08").channels[0].quantity, Decimal("5")
        )
        self.assertEqual(
            self.calculate(old, new, month="2026-09").channels[0].quantity, Decimal("0")
        )

    def test_invalid_histories_are_rejected_even_outside_requested_month(self):
        valid = episode("one", "10", "20")
        invalid = [
            (valid, replace(valid, episode_id="two")),  # duplicate boundaries
            (
                valid,
                replace(
                    valid,
                    opening=MeterBoundary("2026-07", 0),
                    closing=MeterBoundary("2026-07", 1),
                ),
            ),
            (episode("open", "1"), episode("later", "2", "3", 2)),
            (replace(valid, closing=MeterBoundary("2026-06", 0)),),
            (replace(valid, closing=MeterBoundary("2026-05", 0)),),
            (replace(valid, stream_id="other"),),
            (replace(valid, episode_id=""),),
            (replace(valid, opening_values=()),),
            (replace(valid, closing_values=()),),
            (replace(valid, closing_values=None),),
            (replace(valid, opening_values=values(unknown="10")),),
            (replace(valid, opening_values=values(total="10") * 2),),
            (replace(valid, opening=MeterBoundary("2026-13", 0)),),
            (replace(valid, opening=MeterBoundary("0000-01", 0)),),
            (replace(valid, opening=MeterBoundary("2026-06", -1)),),
            (replace(valid, opening=MeterBoundary("2026-06", True)),),
            (
                replace(
                    valid, readings=(MonthlyReading("2026-06", values(total="15")),)
                ),
            ),
            (
                replace(
                    valid, readings=(MonthlyReading("2026-05", values(total="15")),)
                ),
            ),
        ]
        for history in invalid:
            with self.subTest(history=history), self.assertRaises(MeteringError):
                self.calculate(*history, month="2027-01")

    def test_invalid_monthly_inputs_and_decreases(self):
        active = episode("one", "10")
        invalid_readings = [
            (MonthlyReading("2026-06", values(total="9")),),
            (
                MonthlyReading("2026-06", values(total="12")),
                MonthlyReading("2026-07", values(total="11")),
            ),
            (MonthlyReading("2026-06", values(total="12")),) * 2,
            (MonthlyReading("2026-06", values(unknown="12")),),
            (MonthlyReading("2026-6", values(total="12")),),
            (MonthlyReading("2026-06", values(total="12") * 2),),
        ]
        for readings in invalid_readings:
            with self.subTest(readings=readings), self.assertRaises(MeteringError):
                self.calculate(replace(active, readings=readings))
        with self.assertRaises(MeteringError):
            self.calculate(episode("decreasing-close", "10", "9"))
        later = replace(
            active,
            closing=MeterBoundary("2026-07", 0),
            closing_values=values(total="11"),
            readings=(MonthlyReading("2026-06", values(total="12")),),
        )
        with self.assertRaises(MeteringError):
            self.calculate(later)

    def test_nonfinite_negative_and_non_decimal_values(self):
        for value in (
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
            Decimal("-1"),
            10,
            "10",
            True,
        ):
            with self.subTest(value=value), self.assertRaises(MeteringError):
                self.calculate(
                    replace(
                        episode("one", "10"),
                        opening_values=(ChannelValue("total", value),),  # type: ignore[arg-type]
                    )
                )

    def test_invalid_stream_identity_and_channels(self):
        for stream in (
            replace(self.stream, stream_id=""),
            replace(self.stream, household_id=""),
            replace(self.stream, channels=()),
            replace(self.stream, channels=self.stream.channels * 2),
            replace(self.stream, channels=(MeasurementChannel("", "water", "m3"),)),
        ):
            with self.subTest(stream=stream), self.assertRaises(MeteringError):
                calculate_monthly_consumption(stream, (), "2026-06")
        with self.assertRaises(MeteringError):
            self.calculate(month="2026-00")

    def test_public_collections_are_immutable_and_mutable_inputs_rejected(self):
        result = self.calculate()
        with self.assertRaises(FrozenInstanceError):
            result.month = "2026-07"  # type: ignore[misc]
        with self.assertRaises(MeteringError):
            calculate_monthly_consumption(self.stream, [], "2026-06")  # type: ignore[arg-type]
        with self.assertRaises(MeteringError):
            self.calculate(replace(episode("one", "10"), opening_values=[]))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
