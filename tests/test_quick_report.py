import unittest
from decimal import Decimal

from core.period_workflow import MeterReadingSnapshot
from presentation.quick_report import build_quick_report


class Utility:
    def __init__(self, key, title, account="", readings=()):
        self.service_key = key
        self.title = title
        self.account_number = account
        self.readings = readings


class Details:
    def __init__(self, utilities):
        self.utilities = utilities


def reading(key, title, value):
    return MeterReadingSnapshot(key, title, "", Decimal(value))


class QuickReportTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
