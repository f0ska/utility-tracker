import sqlite3
import tempfile
import unittest
from decimal import Decimal
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import db
from application import build_application_services
from core.period_workflow import AmountUpdate, NamedValue, UtilityPeriodInput
from core.catalog import UtilityDefinition
from core.services import BillingMode, PaymentStatus
from core.payments import PaymentAmountChoice
from adapters.sqlite_catalog import SQLiteUtilityCatalog
from core.tariff_settings import TariffSettingKind
from db_migrations import default_entry_period


class ApplicationServicesTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path = db.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "application.sqlite3"
        db.DB_PATH = self.path
        db.init_db()

        def connections():
            connection = sqlite3.connect(self.path)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        self.services = build_application_services(
            connections,
            clock=lambda: datetime(2026, 7, 22, 23, 30, tzinfo=ZoneInfo("Europe/Kyiv")),
        )

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_period_use_case_is_available_through_the_facade(self):
        period = default_entry_period()
        self.services.save_period(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("100")),
                NamedValue("day", Decimal("200")),
            ),
        ),))

        details = self.services.utility_details(period, "electricity")
        self.assertEqual([Decimal("100"), Decimal("200")], [
            reading.value for reading in details.readings
        ])

    def test_tariff_orchestration_updates_normalized_and_legacy_storage(self):
        period = default_entry_period()
        setting = next(
            item for item in self.services.tariff_settings(period)
            if item.kind is TariffSettingKind.RATE
            and item.service_key == "electricity"
            and item.component_key == "day"
        )

        self.services.save_tariff_changes(
            ((setting, Decimal("9.25")),), period, False,
        )

        refreshed = next(
            item for item in self.services.tariff_settings(period)
            if item.service_key == "electricity" and item.component_key == "day"
        )
        self.assertEqual(Decimal("9.25"), refreshed.value)
        with db.get_connection() as conn:
            legacy = conn.execute(
                "SELECT value FROM tariffs WHERE service_name='electricity_day'"
            ).fetchone()[0]
        self.assertEqual(4.32, legacy)

    def test_payment_date_comes_from_injected_kyiv_clock(self):
        period = default_entry_period()
        self.services.save_period(period, (UtilityPeriodInput(
            "electricity", readings=(
                NamedValue("night", Decimal("100")),
                NamedValue("day", Decimal("200")),
            ),
        ),))

        self.services.record_payment(
            period, "electricity", Decimal("0"), PaymentStatus.PAID,
        )

        self.assertEqual(
            "2026-07-22",
            self.services.utility_details(period, "electricity").paid_date,
        )

    def test_payment_choice_is_resolved_inside_application_services(self):
        SQLiteUtilityCatalog().save(UtilityDefinition(
            key="heating", title="Heating", billing_mode=BillingMode.BILLED_ONLY,
            sort_order=20,
        ))
        self.services.save_period(period := default_entry_period(), (
            UtilityPeriodInput(
                "heating", billed=AmountUpdate(Decimal("345.67")),
            ),
        ))

        self.services.pay(
            period, "heating", PaymentAmountChoice.BILLED,
        )

        details = self.services.utility_details(period, "heating")
        self.assertEqual(Decimal("345.67"), details.paid)
        self.assertEqual("2026-07-22", details.paid_date)

    def test_custom_service_account_appears_automatically(self):
        SQLiteUtilityCatalog().save(UtilityDefinition(
            key="heating", title="Опалення", billing_mode=BillingMode.BILLED_ONLY,
            account_key="heating_account", sort_order=20,
        ))

        accounts = {item.key: item for item in self.services.accounts()}
        self.assertIn("heating_account", accounts)
        self.assertEqual("Опалення", accounts["heating_account"].title)

        self.services.save_accounts({"heating_account": " H-42 "})
        refreshed = {item.key: item for item in self.services.accounts()}
        self.assertEqual("H-42", refreshed["heating_account"].account_number)


if __name__ == "__main__":
    unittest.main()
