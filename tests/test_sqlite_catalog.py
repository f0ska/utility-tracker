import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.services import BillingMode


class SQLiteUtilityCatalogTests(unittest.TestCase):
    def setUp(self):
        self._original_db_path = db.DB_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._temp_dir.name) / "catalog.sqlite3"
        db.init_db()
        self.catalog = SQLiteUtilityCatalog()

    def tearDown(self):
        db.DB_PATH = self._original_db_path
        self._temp_dir.cleanup()

    def test_round_trips_billed_only_heating(self):
        heating = UtilityDefinition(
            key="heating", title="Теплопостачання",
            billing_mode=BillingMode.BILLED_ONLY,
            account_number="H-1", empty_description="Сума з платіжки",
            sort_order=5,
        )

        self.catalog.save(heating)

        self.assertEqual(heating, self.catalog.get("heating"))

    def test_new_fixed_service_is_added_to_the_latest_period(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-07', 'garbage', '118.07', NULL, '0', 0)
            """)
            conn.commit()

        self.catalog.save(UtilityDefinition(
            key="internet", title="Інтернет", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Місячна плата", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01", Decimal("250")),),
            ),),
        ))

        internet = NormalizedPeriodReader().get_utility_details(
            "2026-07", "internet",
        )
        assert internet is not None
        self.assertEqual(Decimal("250.00"), internet.calculated)

    def test_new_metered_service_is_not_added_without_readings(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO charges(
                    period, service_key, calculated, billed, paid, status
                ) VALUES ('2026-07', 'garbage', '118.07', NULL, '0', 0)
            """)
            conn.commit()

        self.catalog.save(UtilityDefinition(
            key="hot_water", title="Гаряча вода", billing_mode=BillingMode.METERED,
            channels=(MeterChannelDefinition("main", "Показник", "м³"),),
            components=(TariffComponentDefinition(
                "supply", "Постачання", ChargeKind.METERED,
                channel_key="main",
                rates=(TariffRateDefinition("2026-01", Decimal("25")),),
            ),),
        ))

        self.assertIsNone(NormalizedPeriodReader().get_utility_details(
            "2026-07", "hot_water",
        ))

    def test_round_trips_hot_water_with_meter_and_subscription(self):
        hot_water = UtilityDefinition(
            key="hot_water", title="Гаряча вода",
            billing_mode=BillingMode.METERED,
            account_number="HW-1", reading_caption="Показник:",
            empty_description="Показник:", sort_order=6,
            channels=(
                MeterChannelDefinition("main", "Гаряча вода", "м³", True),
            ),
            components=(
                TariffComponentDefinition(
                    "supply", "Постачання", ChargeKind.METERED,
                    channel_key="main", rates=(
                        TariffRateDefinition("2026-07-01", Decimal("25.50")),
                    ),
                ),
                TariffComponentDefinition(
                    "subscription", "Абонплата", ChargeKind.FIXED,
                    rates=(TariffRateDefinition("2026-07-01", Decimal("30.00")),),
                ),
            ),
        )

        self.catalog.save(hot_water)

        self.assertEqual(hot_water, self.catalog.get("hot_water"))
        with db.get_connection() as conn:
            basis = conn.execute("""
                SELECT obligation_basis FROM utility_services
                WHERE key = 'hot_water'
            """).fetchone()[0]
        self.assertEqual("calculated", basis)

    def test_reconfiguration_deactivates_removed_zone_without_deleting_it(self):
        def electricity(zone_count):
            channels = tuple(
                MeterChannelDefinition(f"zone_{number}", f"Зона {number}", "кВт·год")
                for number in range(1, zone_count + 1)
            )
            return UtilityDefinition(
                key="custom_electricity", title="Світло",
                billing_mode=BillingMode.METERED,
                channels=channels,
                components=tuple(
                    TariffComponentDefinition(
                        channel.key, channel.title, ChargeKind.METERED,
                        channel_key=channel.key,
                    ) for channel in channels
                ),
            )

        self.catalog.save(electricity(3))
        self.catalog.save(electricity(2))

        loaded = self.catalog.get("custom_electricity")
        assert loaded is not None
        self.assertEqual(["zone_1", "zone_2"], [item.key for item in loaded.channels])
        with db.get_connection() as conn:
            zone_three = conn.execute("""
                SELECT active FROM meter_channels
                WHERE service_key = 'custom_electricity' AND key = 'zone_3'
            """).fetchone()
        self.assertEqual(0, zone_three["active"])

    def test_invalid_channel_reference_rolls_back_whole_definition(self):
        invalid = UtilityDefinition(
            key="hot_water", title="Гаряча вода",
            billing_mode=BillingMode.METERED,
            components=(
                TariffComponentDefinition(
                    "supply", "Постачання", ChargeKind.METERED,
                    channel_key="missing",
                ),
            ),
        )

        with self.assertRaisesRegex(ValueError, "Unknown meter channel"):
            self.catalog.save(invalid)

        self.assertIsNone(self.catalog.get("hot_water"))

    def test_list_returns_catalog_order(self):
        self.catalog.save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=5,
        ))

        self.assertEqual(
            ["electricity", "gas", "gas_dist", "water", "garbage", "heating"],
            [item.key for item in self.catalog.list()],
        )

    def test_legacy_owned_services_are_read_only_during_transition(self):
        electricity = self.catalog.get("electricity")
        assert electricity is not None

        with self.assertRaisesRegex(ValueError, "Legacy-owned utility"):
            self.catalog.save(electricity)

    def test_complete_save_replaces_tariff_history_including_gaps(self):
        component = TariffComponentDefinition(
            "monthly", "Місячна плата", ChargeKind.FIXED,
            rates=(
                TariffRateDefinition("2026-05-01", Decimal("100")),
                TariffRateDefinition("2026-06-01", None),
                TariffRateDefinition("2026-07-01", Decimal("120")),
            ),
        )
        definition = UtilityDefinition(
            key="hoa", title="ОСББ", billing_mode=BillingMode.FIXED,
            components=(component,),
        )
        self.catalog.save(definition)
        self.assertEqual(definition, self.catalog.get("hoa"))

        cleared = UtilityDefinition(
            key="hoa", title="ОСББ", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Місячна плата", ChargeKind.FIXED,
            ),),
        )
        self.catalog.save(cleared)
        self.assertEqual(cleared, self.catalog.get("hoa"))

    def test_explicit_mode_round_trips_without_structural_inference(self):
        definition = UtilityDefinition(
            key="meter_later", title="Лічильник пізніше",
            billing_mode=BillingMode.METERED,
        )
        self.catalog.save(definition)
        loaded = self.catalog.get("meter_later")
        assert loaded is not None
        self.assertEqual(BillingMode.METERED, loaded.billing_mode)

    def test_invalid_tariff_values_are_rejected(self):
        for rate in (
            TariffRateDefinition("2026-99", Decimal("1")),
            TariffRateDefinition("2026-07", Decimal("NaN")),
            TariffRateDefinition("2026-07", Decimal("-1")),
        ):
            with self.subTest(rate=rate):
                definition = UtilityDefinition(
                    key="invalid_rate", title="Invalid",
                    billing_mode=BillingMode.FIXED,
                    components=(TariffComponentDefinition(
                        "fee", "Fee", ChargeKind.FIXED, rates=(rate,)
                    ),),
                )
                with self.assertRaises(ValueError):
                    self.catalog.save(definition)

    def test_historical_channel_metadata_cannot_be_rewritten(self):
        original = UtilityDefinition(
            key="metered", title="Metered", billing_mode=BillingMode.METERED,
            channels=(MeterChannelDefinition("main", "Main", "m3"),),
        )
        self.catalog.save(original)
        with db.get_connection() as conn:
            channel_id = conn.execute("""
                SELECT id FROM meter_channels WHERE service_key = 'metered' AND key = 'main'
            """).fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO periods(period) VALUES ('2026-07')")
            conn.execute(
                "INSERT INTO meter_readings(period, channel_id, value) VALUES ('2026-07', ?, '10')",
                (channel_id,),
            )
            conn.commit()

        changed = UtilityDefinition(
            key="metered", title="Metered", billing_mode=BillingMode.METERED,
            channels=(MeterChannelDefinition("main", "Renamed", "litres"),),
        )
        with self.assertRaisesRegex(ValueError, "historically referenced channel"):
            self.catalog.save(changed)

        self.assertEqual(original, self.catalog.get("metered"))

    def test_historically_referenced_channel_cannot_be_omitted(self):
        original = UtilityDefinition(
            key="metered", title="Metered", billing_mode=BillingMode.METERED,
            channels=(MeterChannelDefinition("main", "Main", "m3"),),
        )
        self.catalog.save(original)
        with db.get_connection() as conn:
            channel_id = conn.execute("""
                SELECT id FROM meter_channels
                WHERE service_key = 'metered' AND key = 'main'
            """).fetchone()[0]
            conn.execute("INSERT OR IGNORE INTO periods(period) VALUES ('2026-07')")
            conn.execute(
                "INSERT INTO meter_readings(period, channel_id, value) VALUES ('2026-07', ?, '10')",
                (channel_id,),
            )
            conn.commit()

        without_channel = UtilityDefinition(
            key="metered", title="Metered", billing_mode=BillingMode.METERED,
        )
        with self.assertRaisesRegex(ValueError, "Cannot remove historically referenced channel"):
            self.catalog.save(without_channel)

        self.assertEqual(original, self.catalog.get("metered"))

    def test_billing_definition_is_frozen_after_first_charge(self):
        original = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01-01", Decimal("100")),),
            ),),
        )
        self.catalog.save(original)
        with db.get_connection() as conn:
            conn.execute("INSERT OR IGNORE INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO charges(period, service_key, calculated, paid, status)
                VALUES ('2026-07', 'hoa', '100', '0', 0)
            """)
            conn.commit()

        changed = UtilityDefinition(
            key="hoa", title="HOA", billing_mode=BillingMode.FIXED,
            components=(TariffComponentDefinition(
                "monthly", "Monthly", ChargeKind.FIXED,
                rates=(TariffRateDefinition("2026-01-01", Decimal("120")),),
            ),),
        )
        with self.assertRaisesRegex(ValueError, "historical charges"):
            self.catalog.save(changed)

        self.assertEqual(original, self.catalog.get("hoa"))

    def test_account_identity_is_frozen_after_first_charge(self):
        original = UtilityDefinition(
            key="heating", title="Heating",
            billing_mode=BillingMode.BILLED_ONLY,
            account_key="building",
        )
        self.catalog.save(original)
        with db.get_connection() as conn:
            conn.execute("INSERT OR IGNORE INTO periods(period) VALUES ('2026-07')")
            conn.execute("""
                INSERT INTO charges(period, service_key, billed, paid, status)
                VALUES ('2026-07', 'heating', '100', '0', 0)
            """)
            conn.commit()

        changed = UtilityDefinition(
            key="heating", title="Heating",
            billing_mode=BillingMode.BILLED_ONLY,
            account_key="other_building",
        )
        with self.assertRaisesRegex(ValueError, "account identity"):
            self.catalog.save(changed)

        loaded = self.catalog.get("heating")
        assert loaded is not None
        self.assertEqual("building", loaded.account_key)


    def test_enrollment_predicates_and_latest_period(self):
        from dataclasses import replace
        from unittest.mock import patch

        from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow

        definition = UtilityDefinition('new_billed', 'New billed', BillingMode.BILLED_ONLY)
        # Saving with no period writes a complete definition without creating a period.
        self.catalog.save(definition)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM periods').fetchone()[0], 0)
            conn.executemany('INSERT INTO periods(period) VALUES (?)', [('2026-06',), ('2026-08',), ('2026-07',)])
            conn.commit()
        with patch.object(SQLiteNormalizedPeriodWorkflow, 'add_to_latest_period') as enroll:
            self.catalog.save(replace(definition, title='Edited'))
            self.catalog.save(UtilityDefinition('inactive', 'Inactive', BillingMode.BILLED_ONLY, active=False))
            enroll.assert_not_called()
        self.catalog.save(UtilityDefinition('latest_billed', 'Latest', BillingMode.BILLED_ONLY))
        with db.get_connection() as conn:
            rows = conn.execute("SELECT period, calculated, billed FROM charges WHERE service_key='latest_billed'").fetchall()
            self.assertEqual([tuple(row) for row in rows], [('2026-08', None, None)])
            before = tuple(conn.iterdump())
            self.assertIsNone(SQLiteNormalizedPeriodWorkflow().add_to_latest_period(conn, 'latest_billed'))
            self.assertEqual(tuple(conn.iterdump()), before)

    def test_failure_after_enrollment_rolls_back_complete_definition_on_borrowed_connection(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow

        definition = UtilityDefinition('atomic_catalog', 'Atomic', BillingMode.FIXED,
            account_number='A-1', channels=(MeterChannelDefinition('extra', 'Extra', 'm3'),),
            components=(TariffComponentDefinition('fee', 'Fee', ChargeKind.FIXED,
                rates=(TariffRateDefinition('2026-01', Decimal('12.34')),)),))
        with db.get_connection() as conn:
            conn.execute("INSERT INTO periods(period) VALUES ('2026-08')")
            conn.commit()
            before = tuple(conn.iterdump())
            @contextmanager
            def borrowed():
                yield conn
            original = SQLiteNormalizedPeriodWorkflow.add_to_latest_period
            def fail(workflow, supplied, key):
                self.assertIs(supplied, conn)
                original(workflow, supplied, key)
                self.assertIsNotNone(conn.execute("SELECT 1 FROM charges WHERE service_key='atomic_catalog'").fetchone())
                raise RuntimeError('after enrollment')
            with patch.object(SQLiteNormalizedPeriodWorkflow, 'add_to_latest_period', fail):
                with self.assertRaisesRegex(RuntimeError, 'after enrollment'):
                    SQLiteUtilityCatalog(borrowed).save(definition)
            self.assertEqual(tuple(conn.iterdump()), before)

    def test_reader_missing_key_and_exact_ordered_gap_rates(self):
        from adapters.sqlite_catalog_reader import load_utility_definition
        definition = UtilityDefinition('ordered', 'Ordered', BillingMode.METERED,
            account_number='exact-account', channels=(MeterChannelDefinition('z', 'Z', 'm3'), MeterChannelDefinition('a', 'A', 'm3')),
            components=(TariffComponentDefinition('usage', 'Usage', ChargeKind.METERED, channel_key='z',
                rates=(TariffRateDefinition('2026-01-01', Decimal('0.123456789')), TariffRateDefinition('2026-02-01', None))),))
        self.catalog.save(definition)
        loaded = self.catalog.get('ordered')
        self.assertEqual(loaded, definition)
        self.assertIn(definition, self.catalog.list())
        with db.get_connection() as conn:
            self.assertIsNone(load_utility_definition(conn, 'missing'))


if __name__ == "__main__":
    unittest.main()
