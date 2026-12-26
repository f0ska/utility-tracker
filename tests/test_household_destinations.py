"""Literal output checks across scoped desktop destinations and workbook cells."""
from datetime import datetime
from decimal import Decimal

from openpyxl import Workbook

from adapters.excel_export import build_periods_workbook
from adapters.household_ledger import HouseholdLedger
from adapters.household_periods import HouseholdPeriodReader
from application.desktop.read_workflow import DesktopReadWorkflow
from core.households import HouseholdContext
from presentation.quick_report import build_quick_report
from tests.test_household_periods import HouseholdFixture


class HouseholdDestinationTests(HouseholdFixture):
    def reader(self, household):
        return DesktopReadWorkflow(
            HouseholdPeriodReader(self.periods, household),
            HouseholdLedger(self.store, household),
            build_periods_workbook, lambda: datetime(2026, 2, 21),
            HouseholdContext('household', household, 1),
            quick_report_builder=build_quick_report,
        )

    def test_literal_saved_bound_roles_reach_report_details_and_workbook(self):
        household, service, account, plan = self.saved_role_fixture()
        saved = self.periods.read(household, '2026-01')
        def observe():
            reader = self.reader(household)
            details = reader.details('2026-01')
            rows = details.utilities[0].readings
            assert rows is not None
            self.assertEqual(('Ніч', 'День'), tuple(row.values[0] for row in rows.rows))
            self.assertEqual(('100 кВт·год', '250 кВт·год'), tuple(row.values[1] for row in rows.rows))
            report = reader.quick_report('2026-01')
            self.assertEqual('Реквізити + показники (Ніч/День):', report.cards[0].items[0].label)
            self.assertEqual('RPT-1 100 250', report.cards[0].items[0].text)
            workbook = reader.build_export(reader.export_form().submission('2026-01', '2026-01')).workbook
            assert isinstance(workbook, Workbook)
            self.assertEqual(6, workbook['Показники'].max_row)
            self.assertEqual([('night', 'Ніч', 100, 90), ('day', 'День', 250, 230)], [tuple(row) for row in workbook['Показники'].iter_rows(min_row=5, min_col=4, max_col=7, values_only=True)])
            self.assertEqual(50, workbook['Періоди']['B5'].value)
            self.assertEqual(saved, self.periods.read(household, '2026-01'))
        observe()
        self.change_saved_role_configuration(household, service, account, plan)
        observe()

    def test_all_destinations_keep_duplicate_instances_and_scoped_amounts(self):
        self.install(self.a, 'a')
        self.install(self.b, 'b')
        self.add_service(self.a, 'a', 'Hot water')
        self.save(self.a, '2026-01', '110')
        self.save(self.b, '2026-01', '107')
        reader = self.reader(self.a)
        self.assertEqual({'Water', 'Hot water'}, {c.title for c in reader.dashboard().cards})
        self.assertEqual('0.00 грн', reader.history().periods[0].paid_total_display)
        self.assertEqual('246.00 грн', reader.details('2026-01').summary.rows[-1].values[3])
        report = reader.quick_report('2026-01')
        self.assertEqual({'Water', 'Hot water'}, {c.title for c in report.cards})
        self.assertEqual([('110',), ('110',)], [tuple(i.text for i in c.items) for c in report.cards])
        artifact = reader.build_export(reader.export_form().submission('2026-01', '2026-01'))
        workbook = artifact.workbook
        assert isinstance(workbook, Workbook)
        self.assertEqual(246, workbook['Періоди']['B5'].value)
        self.assertEqual(6, workbook['Нарахування'].max_row)
        self.assertEqual(5, workbook['Розрахунки'].max_row)
        self.assertEqual(246, workbook['Розрахунки']['E5'].value)
        self.assertEqual(110, workbook['Показники']['F5'].value)
        self.assertEqual(self.a, workbook['Про експорт']['B4'].value)
        self.assertEqual('Комуналка_A_2026-01.xlsx', artifact.suggested_filename)
        self.save(self.a, '2026-02', '120')
        self.conn.execute('UPDATE metering_households SET name=? WHERE household_id=?', (' Дача: "Сад/2" ', self.a))
        self.conn.commit()
        artifact = reader.build_export(reader.export_form().submission('2026-01', '2026-02'))
        self.assertEqual('Комуналка_Дача_Сад_2_2026-01_2026-02.xlsx', artifact.suggested_filename)
        self.assertEqual('87.00 грн', self.reader(self.b).details('2026-01').summary.rows[-1].values[3])

    def test_historical_labels_and_submission_account_do_not_follow_assignments(self):
        self.install(self.a, 'a')
        service = self.services[self.a]
        self.save(self.a, '2026-01', '110')
        other = self.store.create_account(self.a, 'New')
        self.store.assign_service(self.a, service.service_id, '2026-02', other.account_id, self.plan.plan_id, expected_revision=service.revision)
        reader = self.reader(self.a)
        details = reader.details('2026-01')
        assert details.utilities[0].account_text is not None
        self.assertIn('same text', details.utilities[0].account_text)
        self.assertIn('не вказаний', details.utilities[0].account_text)
        self.assertEqual(('110',), tuple(i.text for i in reader.quick_report('2026-01').cards[0].items))
        self.assertEqual(Decimal('-123'), HouseholdLedger(self.store, self.a).get(self.accounts[self.a].account_id).balance)

    def test_absent_meter_does_not_fabricate_report_readings(self):
        self.save(self.a, '2026-01')
        reader = self.reader(self.a)
        self.assertEqual((), reader.quick_report('2026-01').cards)
        self.assertIsNone(reader.details('2026-01').utilities[0].readings)
