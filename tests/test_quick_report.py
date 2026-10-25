import unittest
from decimal import Decimal

from application.household_storage import QuickReportContext
from core.period_workflow import MeterReadingSnapshot
from presentation.quick_report import build_quick_report
from tests.test_household_periods import HouseholdFixture


class Utility:
    def __init__(
        self, key, title, account="", readings=(), channel_keys=(),
        reading_account="", reading_account_key="",
    ):
        self.preset_key = ''
        self.submission_account_explicit = False
        self.quick_report_context: QuickReportContext | None = None
        self.episode_provenance: object | None = None
        self.service_key = key
        self.title = title
        self.account_number = account
        self.account_key = key
        self.reading_account_number = reading_account
        self.reading_account_key = reading_account_key or key
        self.readings = readings
        self.active_channel_keys = channel_keys


class Details:
    def __init__(self, utilities):
        self.utilities = utilities


def reading(key, title, value):
    return MeterReadingSnapshot(key, title, "", Decimal(value))


class QuickReportTests(unittest.TestCase):
    def test_imported_context_preserves_all_original_report_decisions(self):
        cases = (
            ('electricity', 'Custom electricity', 'E', ('night','day'), ('100','250'), 'E', 'electricity', False),
            ('electricity', '', 'E', ('main',), ('500',), '', 'electricity', False),
            ('electricity', 'Three zones', 'E', ('night','day','peak'), ('100','250','75'), '', 'foreign-reading', False),
            ('gas', 'Custom gas', 'G', ('main',), ('321',), '', 'gas', False),
            ('gas', '', 'G', ('main',), ('321',), '', 'foreign-reading', False),
            ('water', 'Custom water', 'W', ('main',), ('88',), 'R', 'foreign-reading', False),
            ('water', 'No readings', 'W', (), (), '', 'water', False),
            ('gas', 'No readings', 'G', (), (), '', 'gas', False),
            ('gas_dist', 'Skipped', 'G', ('main',), ('70',), 'R', 'gas_dist', False),
            ('water', 'Explicit empty', 'W', (), (), '', 'water', True),
        )
        for kind,title,account,keys,values,reading_account,reading_key,explicit in cases:
            source = Utility(kind,title,account,tuple(reading(key,key,value) for key,value in zip(keys,values,strict=True)),keys,reading_account,reading_key)
            source.submission_account_explicit = explicit
            target = Utility('translated-instance',title,account,source.readings,keys,reading_account,reading_key)
            target.account_key = 'translated-account'
            target.preset_key = kind
            target.submission_account_explicit = True
            target.quick_report_context = QuickReportContext(source.service_key,'',source.account_key,explicit)
            with self.subTest(kind=kind,title=title):
                self.assertEqual(build_quick_report(Details((source,))),build_quick_report(Details((target,))))
        source = Utility('gas','Episode absent','G',(),(),'', 'gas')
        source.episode_provenance = object()
        target = Utility('target','Episode absent','G',(),(),'', 'gas')
        target.episode_provenance = source.episode_provenance
        target.preset_key = 'gas'
        target.quick_report_context = QuickReportContext('gas','','gas',False)
        self.assertEqual(build_quick_report(Details((source,))),build_quick_report(Details((target,))))
        # Distinct translated instances must each retain their own card.
        target.readings = (reading('main','Main','10'),)
        self.assertEqual(2,len(build_quick_report(Details((target,target)))))

    def test_electricity_uses_known_one_two_and_three_zone_templates(self):
        cases = (
            ((reading("main", "Показник", "500"),), "E-1 500"),
            ((
                reading("night", "Ніч", "100"),
                reading("day", "День", "250"),
            ), "E-1 100 250"),
            ((
                reading("night", "Ніч", "100"),
                reading("day", "День", "250"),
                reading("peak", "Пік", "75"),
            ), "E-1 100 250 75"),
        )
        for readings, expected in cases:
            with self.subTest(zones=len(readings)):
                details = Details((
                    Utility("electricity", "Електрика", "E-1", readings),
                ))

                card = build_quick_report(details)[0]

                self.assertEqual((expected,), tuple(
                    item.text for item in card.items
                ))

    def test_preserves_provider_specific_builtin_copy_actions(self):
        details = Details((
            Utility("electricity", "Електрика", "E-123", (
                reading("night", "Ніч", "100.4"),
                reading("day", "День", "250.6"),
            )),
            Utility("gas", "Газ", "G-456", (
                reading("meter", "Показник", "321.2"),
            )),
            Utility("water", "Водоканал", "W-789", (
                reading("meter", "Показник", "88.7"),
            )),
        ))

        cards = build_quick_report(details)

        self.assertEqual(("E-123 100 251",), tuple(
            item.text for item in cards[0].items
        ))
        self.assertEqual(("G-456", "321"), tuple(
            item.text for item in cards[1].items
        ))
        self.assertEqual(("W-789", "89"), tuple(
            item.text for item in cards[2].items
        ))
        self.assertEqual(("Електрика", "Газ", "Водоканал"), tuple(
            card.title for card in cards
        ))

    def test_gas_report_uses_distribution_reading_account(self):
        details = Details((Utility(
            "gas", "Газ", "SUPPLIER-1",
            (reading("meter", "Показник", "321.2"),),
            reading_account="DISTRIBUTION-2",
            reading_account_key="gas_dist",
        ),))

        card = build_quick_report(details)[0]

        self.assertEqual(
            ("DISTRIBUTION-2", "321"),
            tuple(item.text for item in card.items),
        )

    def test_gas_report_does_not_substitute_supplier_account_when_reading_account_is_blank(self):
        details = Details((Utility(
            "gas", "Газ", "SUPPLIER-1",
            (reading("meter", "Показник", "321.2"),),
            reading_account_key="gas_dist",
        ),))

        card = build_quick_report(details)[0]

        self.assertEqual(("321",), tuple(item.text for item in card.items))

    def test_incomplete_two_zone_data_does_not_use_one_zone_template(self):
        details = Details((Utility(
            "electricity", "Електрика", "E-1",
            (reading("day", "День", "250"),),
            ("night", "day"),
        ),))

        card = build_quick_report(details)[0]

        self.assertEqual(("E-1", "250"), tuple(
            item.text for item in card.items
        ))

    def test_custom_service_uses_separate_atomic_copy_actions(self):
        details = Details((Utility("hot_water", "Гаряча вода", "H-10", (
            reading("kitchen", "Кухня", "12.30"),
            reading("bathroom", "Ванна", "45"),
        )),))

        card = build_quick_report(details)[0]

        self.assertEqual(
            ("H-10", "12.30", "45"),
            tuple(item.text for item in card.items),
        )

    def test_service_without_meter_is_excluded_even_with_account(self):
        details = Details((Utility(
            "garbage", "Вивіз сміття", "GB-1", (), ()
        ),))

        self.assertEqual((), build_quick_report(details))


if __name__ == "__main__":
    unittest.main()


class SavedHouseholdQuickReportTests(HouseholdFixture):
    def test_actual_saved_bound_roles_use_literal_night_day_payload(self):
        from adapters.household_periods import HouseholdPeriodReader
        household, _, _, _ = self.saved_role_fixture()
        details = HouseholdPeriodReader(self.periods, household).get_period_details('2026-01')
        card = build_quick_report(details)[0]
        self.assertEqual('Реквізити + показники (Ніч/День):', card.items[0].label)
        self.assertEqual('RPT-1 100 250', card.items[0].text)
