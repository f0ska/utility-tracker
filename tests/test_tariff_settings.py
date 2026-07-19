import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from adapters.tariff_settings import SQLiteTariffSettingsReader
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition, UtilityDefinition
from core.services import BillingMode
from core.tariff_settings import (
    TariffSetting,
    TariffSettingKind,
    TariffSettingOwner,
    collect_tariff_setting_changes,
)


class TariffSettingsReaderTests(unittest.TestCase):
    def setUp(self):
        self.original_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "settings.sqlite3"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def test_projects_builtin_rates_default_and_custom_components(self):
        SQLiteUtilityCatalog().save(UtilityDefinition(
            key="heating", title="Тепло", billing_mode=BillingMode.FIXED,
            sort_order=5,
            components=(TariffComponentDefinition(
                "monthly", "Абонплата", ChargeKind.FIXED, unit="грн",
                rates=(TariffRateDefinition("2026-01", Decimal("900")),),
            ),),
        ))

        settings = SQLiteTariffSettingsReader().list("2026-07")
        by_identity = {
            (item.kind, item.service_key, item.component_key): item
            for item in settings
        }

        day = by_identity[(TariffSettingKind.RATE, "electricity", "day")]
        volume = by_identity[(
            TariffSettingKind.QUANTITY_DEFAULT, "gas_dist", "distribution"
        )]
        heating = by_identity[(TariffSettingKind.RATE, "heating", "monthly")]
        self.assertEqual("electricity_day", day.legacy_key)
        self.assertEqual(Decimal("4.32"), day.value)
        self.assertEqual(TariffSettingOwner.LEGACY_RATE, day.owner)
        self.assertEqual("грн/кВт·год", day.unit)
        self.assertEqual(Decimal("70.66"), volume.value)
        self.assertEqual(TariffSettingOwner.QUANTITY_DEFAULT, volume.owner)
        self.assertEqual("м³", volume.unit)
        self.assertEqual(Decimal("900"), heating.value)
        self.assertIsNone(heating.legacy_key)
        self.assertEqual(TariffSettingOwner.NORMALIZED_RATE, heating.owner)
        self.assertEqual("грн", heating.unit)

    def test_builtin_projection_uses_current_legacy_owner(self):
        db.update_tariff("electricity_day", 5.25)

        settings = SQLiteTariffSettingsReader().list("2026-07")
        day = next(
            item for item in settings
            if item.service_key == "electricity" and item.component_key == "day"
        )

        self.assertEqual(Decimal("5.25"), day.value)


class TariffSettingChangesTests(unittest.TestCase):
    def setting(self, value, legacy_key=None, kind=TariffSettingKind.RATE):
        return TariffSetting(
            kind, "heating", "monthly", "Тепло — Абонплата", "грн",
            value, legacy_key,
        )

    def test_unchanged_missing_rate_does_not_block_another_edit(self):
        missing = self.setting(None)
        changed = self.setting(Decimal("900"))

        result = collect_tariff_setting_changes((
            (missing, ""), (changed, "950,50"),
        ))

        self.assertEqual(((changed, Decimal("950.50")),), result)

    def test_blank_clears_normalized_rate(self):
        setting = self.setting(Decimal("900"))

        self.assertEqual(
            ((setting, None),),
            collect_tariff_setting_changes(((setting, "  "),)),
        )

    def test_blank_cannot_clear_legacy_rate_or_quantity_default(self):
        settings = (
            self.setting(Decimal("4.32"), legacy_key="electricity_day"),
            self.setting(
                Decimal("70.66"), kind=TariffSettingKind.QUANTITY_DEFAULT
            ),
        )
        for setting in settings:
            with self.subTest(owner=setting.owner):
                with self.assertRaisesRegex(ValueError, "не може бути порожнім"):
                    collect_tariff_setting_changes(((setting, ""),))


if __name__ == "__main__":
    unittest.main()
