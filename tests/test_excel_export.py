import unittest
from decimal import Decimal
from io import BytesIO

import openpyxl

from adapters.excel_export import build_periods_workbook
from application.household_storage import HouseholdBillDetails, HouseholdPeriodDetails
from core.catalog import ChargeKind
from core.period_workflow import (
    CalculationDetailsStatus,
    ChargeLineSnapshot,
    MeterReadingSnapshot,
)
from core.services import BillingMode
from core.settlement import AccountPeriodSettlementView, SettlementStatus
from tests.test_household_periods import HouseholdFixture


class ExcelExportTests(unittest.TestCase):
    def test_exports_arbitrary_utility_readings_and_snapshot_lines(self):
        utility = HouseholdBillDetails(
            period="2026-06", service_key="hot_water", title="Гаряча вода",
            account_number="HW-1", billing_mode=BillingMode.METERED,
            readings=(MeterReadingSnapshot(
                channel_key="main", title="Лічильник", unit="м³",
                value=Decimal("105.5"), previous=Decimal("100.25"),
            ),),
            lines=(ChargeLineSnapshot(
                component_key="supply", title="Постачання",
                kind=ChargeKind.METERED, unit="м³", quantity=Decimal("5.25"),
                rate=Decimal("42.1234"), amount=Decimal("221.15"),
            ),),
            calculation_details=CalculationDetailsStatus.SNAPSHOT,
            calculated=Decimal("221.15"), billed=Decimal("220"),
        )
        period = HouseholdPeriodDetails(
            period="2026-06", utilities=(utility,),
            calculated_total=Decimal("221.15"), billed_total=Decimal("220"),
            household_id="", household_name="",
        )

        settlements = (AccountPeriodSettlementView(
            period="2026-06", account_key="hot_water", title="Гаряча вода",
            account_number="HW-1", amount=Decimal("220"),
            recorded_payments=Decimal("220"), credit_applied=Decimal("0"),
            balance=Decimal("0"), status=SettlementStatus.SETTLED,
        ),)
        workbook = build_periods_workbook(
            (period,), settlements, "2026-06", "2026-06"
        )

        self.assertEqual(
            ["Періоди", "Нарахування", "Розрахунки", "Показники", "Рядки нарахувань", "Про експорт"],
            workbook.sheetnames,
        )
        self.assertEqual("hot_water", workbook["Нарахування"]["B5"].value)
        self.assertEqual("hot_water", workbook["Розрахунки"]["B5"].value)
        self.assertEqual(
            [
                "Період", "Ключ рахунку", "Послуги", "Особовий рахунок",
                "Зобов’язання", "Сплачено за період",
                "Зараховано з переплати", "Борг", "Переплата", "Статус",
            ],
            [cell.value for cell in workbook["Розрахунки"][4]],
        )
        self.assertEqual(0, workbook["Розрахунки"]["H5"].value)
        self.assertEqual(0, workbook["Розрахунки"]["I5"].value)
        self.assertEqual("Сплачено", workbook["Розрахунки"]["J5"].value)
        self.assertEqual(105.5, workbook["Показники"]["F5"].value)
        self.assertEqual(5.25, workbook["Показники"]["H5"].value)
        self.assertEqual(42.1234, workbook["Рядки нарахувань"]["K5"].value)
        self.assertEqual(221.15, workbook["Рядки нарахувань"]["L5"].value)
        self.assertEqual("4", workbook["Про експорт"]["B1"].value)

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        reopened = openpyxl.load_workbook(output, data_only=False)
        self.assertEqual(105.5, reopened["Показники"]["F5"].value)

    def test_escapes_formula_like_text_after_whitespace_prefixes(self):
        utility = HouseholdBillDetails(
            period="2026-06", service_key="custom",
            title="\t=HYPERLINK(\"x\")", account_number="  +123",
            billing_mode=BillingMode.BILLED_ONLY,
            readings=(), lines=(),
            calculation_details=CalculationDetailsStatus.NOT_APPLICABLE,
            calculated=None, billed=Decimal("10"),
        )
        period = HouseholdPeriodDetails(
            "2026-06", (utility,), Decimal("0"), Decimal("10"), "", "",
        )

        workbook = build_periods_workbook((period,), (), "2026-06", "2026-06")

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        reopened = openpyxl.load_workbook(output, data_only=False)
        self.assertEqual("'\t=HYPERLINK(\"x\")", reopened["Нарахування"]["C5"].value)
        self.assertEqual("'  +123", reopened["Нарахування"]["D5"].value)

    def test_preserves_high_precision_decimal_as_exact_text(self):
        utility = HouseholdBillDetails(
            period="2026-06", service_key="meter", title="Лічильник",
            account_number="", billing_mode=BillingMode.METERED,
            readings=(MeterReadingSnapshot(
                channel_key="main", title="Показник", unit="",
                value=Decimal("123456789012345.678900"), previous=None,
            ),), lines=(),
            calculation_details=CalculationDetailsStatus.UNAVAILABLE_LEGACY,
            calculated=None, billed=None,
        )
        period = HouseholdPeriodDetails(
            "2026-06", (utility,), Decimal("0"), None, "", "",
        )

        workbook = build_periods_workbook((period,), (), "2026-06", "2026-06")
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        reopened = openpyxl.load_workbook(output, data_only=False)

        self.assertEqual(
            "123456789012345.6789", reopened["Показники"]["F5"].value
        )


if __name__ == "__main__":
    unittest.main()


class SavedHouseholdExcelTests(HouseholdFixture):
    def test_actual_saved_bound_roles_export_only_literal_night_day_rows(self):
        from adapters.household_periods import HouseholdPeriodReader
        household, _, _, _ = self.saved_role_fixture()
        details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-01')
        workbook = build_periods_workbook((details,), (), '2026-01', '2026-01')
        self.assertEqual(6, workbook['Показники'].max_row)
        self.assertEqual([('night', 'Ніч', 100, 90), ('day', 'День', 250, 230)], list(workbook['Показники'].iter_rows(min_row=5, min_col=4, max_col=7, values_only=True)))
        self.assertEqual(50, workbook['Періоди']['B5'].value)
