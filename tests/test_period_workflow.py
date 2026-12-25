import unittest
from datetime import date
from decimal import Decimal

from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.period_workflow import (
    AmountUpdate,
    IncompleteMeterReadingsError,
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
    calculate_utility_period,
    validate_complete_meter_readings,
)
from core.services import BillingMode


class PeriodWorkflowCalculationTests(unittest.TestCase):
    def test_redundant_in_month_fixed_rate_keeps_one_half_up_line(self):
        definition = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(
                    TariffRateDefinition("2026-07-01", Decimal("10.005")),
                    TariffRateDefinition("2026-07-15", Decimal("10.005")),
                ),
            ),),
        )

        result = calculate_utility_period("2026-07", definition, UtilityPeriodInput("hoa"))

        assert result is not None
        self.assertEqual(Decimal("10.01"), result.total)
        self.assertEqual(1, len(result.lines))
        self.assertEqual((None, None), (result.lines[0].interval_start, result.lines[0].interval_end))

    def test_changed_fixed_and_quantity_rates_split_with_component_half_up_total(self):
        definition = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(
                TariffComponentDefinition(
                    "monthly", "Monthly", ChargeKind.FIXED,
                    rates=(
                        TariffRateDefinition("2026-07-01", Decimal("10.005")),
                        TariffRateDefinition("2026-07-15", Decimal("20.005")),
                    ),
                ),
                TariffComponentDefinition(
                    "area", "Area", ChargeKind.QUANTITY,
                    rates=(
                        TariffRateDefinition("2026-07-01", Decimal("10.005")),
                        TariffRateDefinition("2026-07-15", Decimal("20.005")),
                    ),
                ),
            ),
        )

        result = calculate_utility_period(
            "2026-07", definition,
            UtilityPeriodInput("hoa", quantities=(NamedValue("area", Decimal("31")),)),
        )

        assert result is not None
        self.assertEqual([
            ("monthly", Decimal("4.52"), "2026-07-01", "2026-07-14"),
            ("monthly", Decimal("10.97"), "2026-07-15", "2026-07-31"),
            ("area", Decimal("140.07"), "2026-07-01", "2026-07-14"),
            ("area", Decimal("340.09"), "2026-07-15", "2026-07-31"),
        ], [
            (line.name, line.amount, line.interval_start, line.interval_end)
            for line in result.lines
        ])

    def test_split_component_rounds_its_exact_total_once(self):
        for quantity, before, after, changed, amounts in (
            # Rounding each interval separately would total 266.77.
            ("12", "14.17", "28.87", "2026-07-15", ("76.79", "189.99")),
            # A repeating daily quantity must not lose a kopeck: 10 / 30 * 10 * 3 + 10 / 30 * 20 * 6.
            ("10", "3", "6", "2026-04-11", ("10.00", "40.00")),
        ):
            with self.subTest(quantity=quantity):
                definition = UtilityDefinition(
                    key="water", title="Water", billing_mode=BillingMode.METERED,
                    components=(TariffComponentDefinition(
                        "supply", "Supply", ChargeKind.METERED, channel_key="main",
                        rates=(
                            TariffRateDefinition("2026-01-01", Decimal(before)),
                            TariffRateDefinition(changed, Decimal(after)),
                        ),
                    ),),
                )
                result = calculate_utility_period(
                    changed[:7], definition, UtilityPeriodInput("water"),
                    metered_quantities=(NamedValue("supply", Decimal(quantity)),),
                )
                assert result is not None
                self.assertEqual(tuple(map(Decimal, amounts)), tuple(line.amount for line in result.lines))
                self.assertEqual(sum(map(Decimal, amounts)), result.total)

    def test_provider_agreement_prices_only_its_interval(self):
        definition = UtilityDefinition(
            key="electricity", title="Electricity", billing_mode=BillingMode.METERED,
            components=(
                TariffComponentDefinition(
                    "energy", "Energy", ChargeKind.METERED, channel_key="main",
                    rates=(
                        TariffRateDefinition("2026-02-15", Decimal("2")),
                        TariffRateDefinition("2026-02-22", Decimal("4")),
                    ),
                ),
                TariffComponentDefinition(
                    "monthly", "Monthly", ChargeKind.FIXED,
                    rates=(TariffRateDefinition("2026-02-15", Decimal("28")),),
                ),
            ),
        )
        result = calculate_utility_period(
            "2026-02", definition, UtilityPeriodInput("electricity"),
            metered_quantities=(NamedValue("energy", Decimal("30")),),
            agreement_interval=(date(2026, 2, 15), date(2026, 3, 1)),
        )
        assert result is not None
        self.assertEqual(Decimal("104.00"), result.total)
        self.assertEqual([
            ("energy", Decimal("15"), Decimal("30.00"), "2026-02-15", "2026-02-21"),
            ("energy", Decimal("15"), Decimal("60.00"), "2026-02-22", "2026-02-28"),
            ("monthly", None, Decimal("14.00"), "2026-02-15", "2026-02-28"),
        ], [
            (line.name, line.consumption, line.amount, line.interval_start, line.interval_end)
            for line in result.lines
        ])

    def test_calculates_arbitrary_zones_and_fixed_charge(self):
        definition = UtilityDefinition(
            key="electricity", title="Electricity",
            billing_mode=BillingMode.METERED,
            channels=(
                MeterChannelDefinition("day", "Day", "kWh"),
                MeterChannelDefinition("night", "Night", "kWh"),
                MeterChannelDefinition("peak", "Peak", "kWh"),
            ),
            components=(
                self._component("day", "day", "4.32"),
                self._component("night", "night", "2.16"),
                self._component("peak", "peak", "6.00"),
                TariffComponentDefinition(
                    "subscription", "Subscription", ChargeKind.FIXED,
                    rates=(TariffRateDefinition("2026-01", Decimal("10")),),
                ),
            ),
        )
        period_input = UtilityPeriodInput(
            "electricity",
            readings=(
                NamedValue("day", Decimal("250")),
                NamedValue("night", Decimal("120")),
                NamedValue("peak", Decimal("310")),
            ),
        )
        previous = (
            NamedValue("day", Decimal("200")),
            NamedValue("night", Decimal("100")),
            NamedValue("peak", Decimal("300")),
        )

        result = calculate_utility_period("2026-07", definition, period_input, previous)

        assert result is not None
        self.assertEqual(Decimal("329.20"), result.total)
        self.assertEqual(["day", "night", "peak", "subscription"], [line.name for line in result.lines])

    def test_rejects_partially_filled_meter_channels(self):
        definition = UtilityDefinition(
            key="electricity", title="Electricity",
            billing_mode=BillingMode.METERED,
            channels=(
                MeterChannelDefinition("night", "Night", "kWh"),
                MeterChannelDefinition("day", "Day", "kWh"),
            ),
            components=(
                self._component("night", "night", "2.16"),
                self._component("day", "day", "4.32"),
            ),
        )

        with self.assertRaisesRegex(
            PeriodCalculationError, "Заповніть показники всіх зон"
        ):
            calculate_utility_period(
                "2026-07", definition,
                UtilityPeriodInput("electricity", readings=(
                    NamedValue("night", Decimal("120")),
                )),
            )

    def test_complete_reading_validation_accepts_iterable_channel_keys(self):
        with self.assertRaisesRegex(
            IncompleteMeterReadingsError,
            "night",
        ):
            validate_complete_meter_readings(
                ("day", "night"),
                (NamedValue("day", Decimal("250")),),
            )

    def test_uses_latest_effective_rate_and_respects_null_gap(self):
        component = TariffComponentDefinition(
            "monthly", "Monthly", ChargeKind.FIXED,
            rates=(
                TariffRateDefinition("2026-01", Decimal("100")),
                TariffRateDefinition("2026-06", None),
                TariffRateDefinition("2026-08", Decimal("120")),
            ),
        )
        definition = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(component,),
        )

        may = calculate_utility_period("2026-05", definition, UtilityPeriodInput("hoa"))
        assert may is not None
        self.assertEqual(Decimal("100.00"), may.total)
        with self.assertRaisesRegex(PeriodCalculationError, "unavailable"):
            calculate_utility_period("2026-07", definition, UtilityPeriodInput("hoa"))

    def test_quantity_component_requires_explicit_value(self):
        definition = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "area", "Area", ChargeKind.QUANTITY,
                rates=(TariffRateDefinition("2026-01", Decimal("12.50")),),
            ),),
        )
        with self.assertRaisesRegex(PeriodCalculationError, "Quantity is required"):
            calculate_utility_period("2026-07", definition, UtilityPeriodInput("hoa"))

        result = calculate_utility_period(
            "2026-07", definition,
            UtilityPeriodInput("hoa", quantities=(NamedValue("area", Decimal("48.5")),)),
        )
        assert result is not None
        self.assertEqual(Decimal("606.25"), result.total)

    def test_billed_only_utility_has_no_program_calculation(self):
        definition = UtilityDefinition(
            key="heating", title="Heating", billing_mode=BillingMode.BILLED_ONLY,
        )
        result = calculate_utility_period(
            "2026-07", definition,
            UtilityPeriodInput("heating", billed=AmountUpdate(Decimal("900"))),
        )
        self.assertIsNone(result)

    def test_calculated_utility_requires_at_least_one_component(self):
        definition = UtilityDefinition(
            key="draft_meter", title="Draft meter",
            billing_mode=BillingMode.METERED,
        )

        with self.assertRaisesRegex(PeriodCalculationError, "no billing components"):
            calculate_utility_period(
                "2026-07", definition, UtilityPeriodInput("draft_meter")
            )

    @staticmethod
    def _component(key, channel_key, rate):
        return TariffComponentDefinition(
            key, key.title(), ChargeKind.METERED, channel_key=channel_key,
            rates=(TariffRateDefinition("2026-01", Decimal(rate)),),
        )


if __name__ == "__main__":
    unittest.main()


class ExplicitMeterQuantityTests(unittest.TestCase):
    def definition(self, split=False):
        rates = (TariffRateDefinition('2026-06-01', Decimal('2.005')),)
        if split:
            rates += (TariffRateDefinition('2026-06-16', Decimal('3.005')),)
        return UtilityDefinition('test', 'Test', BillingMode.METERED,
            channels=(MeterChannelDefinition('day', 'Day', 'u'), MeterChannelDefinition('night', 'Night', 'u')),
            components=(
                TariffComponentDefinition('supply', 'Supply', ChargeKind.METERED, channel_key='day', rates=rates),
                TariffComponentDefinition('drain', 'Drain', ChargeKind.METERED, channel_key='day', rates=rates),
                TariffComponentDefinition('night', 'Night', ChargeKind.METERED, channel_key='night', rates=rates),
                TariffComponentDefinition('fixed', 'Fixed', ChargeKind.FIXED, rates=rates),
                TariffComponentDefinition('area', 'Area', ChargeKind.QUANTITY, rates=rates)))

    def test_equal_complete_lines_for_shared_water_day_night_and_mixed_components(self):
        for split in (False, True):
            for quantity in (Decimal('27'), Decimal('0')):
                definition = self.definition(split)
                ordinary = (NamedValue('area', Decimal('4')),)
                legacy = calculate_utility_period('2026-06', definition,
                    UtilityPeriodInput('test', (NamedValue('day', 100 + quantity), NamedValue('night', Decimal('109'))), ordinary),
                    (NamedValue('day', Decimal('100')), NamedValue('night', Decimal('100'))))
                explicit = calculate_utility_period('2026-06', definition,
                    UtilityPeriodInput('test', quantities=ordinary), metered_quantities=(
                        NamedValue('supply', quantity), NamedValue('drain', quantity), NamedValue('night', Decimal('9'))))
                self.assertEqual(explicit, legacy)
                assert explicit is not None
                self.assertEqual(explicit.lines[0].consumption, quantity / 2 if split else quantity)
        split_result = calculate_utility_period('2026-06', self.definition(True), UtilityPeriodInput('test', quantities=(NamedValue('area', Decimal('4')),)),
            metered_quantities=(NamedValue('supply', Decimal('27')), NamedValue('drain', Decimal('27')), NamedValue('night', Decimal('9'))))
        assert split_result is not None
        self.assertEqual([line.amount for line in split_result.lines[:2]], [Decimal('27.07'), Decimal('40.57')])

    def test_explicit_contract_rejects_invalid_population_values_and_readings(self):
        valid = tuple(NamedValue(key, Decimal('1')) for key in ('supply', 'drain', 'night'))
        invalid = [(), valid[:-1], valid + (valid[0],), valid + (NamedValue('unknown', Decimal('1')),)]
        for value in (None, 1, '2', Decimal('NaN'), Decimal('Infinity'), Decimal('-1')):
            invalid.append((NamedValue('supply', value),) + valid[1:])  # pyright: ignore[reportArgumentType]
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(PeriodCalculationError):
                calculate_utility_period('2026-06', self.definition(), UtilityPeriodInput('test'), metered_quantities=values)
        for current, previous in (((NamedValue('day', None),), ()), ((), (NamedValue('day', None),))):
            with self.assertRaises(PeriodCalculationError):
                calculate_utility_period('2026-06', self.definition(), UtilityPeriodInput('test', current), previous, metered_quantities=valid)

    def test_billed_only_validates_explicit_contract_before_return(self):
        definition = UtilityDefinition('test', 'Test', BillingMode.BILLED_ONLY)
        self.assertIsNone(calculate_utility_period('2026-06', definition, UtilityPeriodInput('test'), metered_quantities=()))
        self.assertIsNone(calculate_utility_period('2026-06', definition, UtilityPeriodInput('test', (NamedValue('unknown', None),))))
        with self.assertRaises(PeriodCalculationError):
            calculate_utility_period('2026-06', definition, UtilityPeriodInput('test'), metered_quantities=(NamedValue('unknown', Decimal('0')),))
