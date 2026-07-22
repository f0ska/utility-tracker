import unittest

from ui.styles import HISTORY_TONE_COLORS


class GtkPresentationContractTests(unittest.TestCase):
    def test_history_adapter_maps_every_workflow_tone(self):
        self.assertTrue({
            "paid", "prepaid", "unpaid", "warning", "neutral",
        }.issubset(HISTORY_TONE_COLORS))


if __name__ == "__main__":
    unittest.main()
