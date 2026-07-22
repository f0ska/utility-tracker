import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import db
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    TariffRateDefinition,
    UtilityDefinition,
)
from core.services import BillingMode


class SQLitePeriodEditorTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self.temp_dir.name) / "editor.sqlite3"
        db.init_db()
        self.catalog = SQLiteUtilityCatalog()
        self.editor = SQLitePeriodEditor()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_projects_catalog_fields_values_defaults_and_billed_only(self):
        self.catalog.save(UtilityDefinition(
            key="hot_water", title="Гаряча вода", billing_mode=BillingMode.METERED,
            sort_order=5,
            channels=(MeterChannelDefinition("main", "Показник", "м³"),),
            components=(TariffComponentDefinition(
                "volume", "Обсяг", ChargeKind.QUANTITY, unit="м³",
                rates=(TariffRateDefinition("2026-01", Decimal("2")),),
            ),),
        ))
        self.catalog.save(UtilityDefinition(
            key="heating", title="Опалення", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=6,
        ))
        with db.get_connection() as conn:
            channel_id = conn.execute(
                "SELECT id FROM meter_channels WHERE service_key='hot_water'"
            ).fetchone()[0]
            component_id = conn.execute(
                "SELECT id FROM tariff_components WHERE service_key='hot_water'"
            ).fetchone()[0]
            conn.execute("INSERT INTO periods(period) VALUES ('2026-07')")
            conn.execute(
                "INSERT INTO meter_readings VALUES ('2026-07', ?, '12.345')",
                (channel_id,),
            )
            conn.execute(
                "INSERT INTO quantity_defaults VALUES (?, '70.66')", (component_id,)
            )
            conn.commit()

        projection = self.editor.load("2026-07")
        by_key = {item.service_key: item for item in projection.utilities}

        self.assertEqual("2026-07", projection.effective_period)
        self.assertEqual(Decimal("12.345"), by_key["hot_water"].readings[0].value)
        self.assertEqual("м³", by_key["hot_water"].readings[0].unit)
        self.assertEqual(Decimal("70.66"), by_key["hot_water"].quantities[0].default)
        self.assertTrue(by_key["heating"].billed_editable)

    def test_later_history_marks_metered_utility_read_only(self):
        self.catalog.save(UtilityDefinition(
            key="metered", title="Metered", billing_mode=BillingMode.METERED,
            sort_order=5,
            channels=(MeterChannelDefinition("main", "Main", "m³"),),
        ))
        with db.get_connection() as conn:
            channel_id = conn.execute(
                "SELECT id FROM meter_channels WHERE service_key='metered'"
            ).fetchone()[0]
            conn.execute("INSERT INTO periods(period) VALUES ('2026-08')")
            conn.execute(
                "INSERT INTO meter_readings VALUES ('2026-08', ?, '20')", (channel_id,)
            )
            conn.commit()

        metered = {item.service_key: item for item in self.editor.load("2026-07").utilities}["metered"]
        self.assertFalse(metered.can_edit)
        self.assertFalse(metered.readings[0].editable)

    def test_marks_service_presence_for_archive_edit_scope(self):
        self.catalog.save(UtilityDefinition(
            key="new_service", title="New", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=20,
        ))

        projection = self.editor.load("2026-07")
        by_key = {item.service_key: item for item in projection.utilities}

        self.assertFalse(by_key["new_service"].exists_in_period)


if __name__ == "__main__":
    unittest.main()
