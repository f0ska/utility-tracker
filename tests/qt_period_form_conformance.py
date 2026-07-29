import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QGroupBox, QLabel, QLineEdit, QPushButton

from application.desktop_contract import PeriodForm, PeriodFormMode, UtilityFieldGroup
from qt_ui.bootstrap import create_qt_application
from qt_ui.period_form import QtPeriodForm
from tests.parity.period_form_cases import period_form


class QtPeriodFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-period-form-test"])

    def setUp(self):
        self.submissions = []
        self.form = QtPeriodForm(period_form(), self.submissions.append)
        self.form.show()
        self.application.processEvents()

    def tearDown(self):
        self.form.close()
        self.form.deleteLater()
        self.application.processEvents()

    def test_dynamic_groups_values_readonly_and_lock_reason_are_rendered(self):
        labels = {
            label.text() for label in self.form.findChildren(QLabel)
        }
        groups = {
            group.title() for group in self.form.findChildren(QGroupBox)
        }
        self.assertIn("Період (РРРР-ММ):", labels)
        self.assertEqual({"Електрика", "Газ (Розподіл)"}, groups)

        entries = self.form.findChildren(QLineEdit)
        by_key = {entry.objectName(): entry for entry in entries}
        self.assertEqual("2026-06", by_key["period"].text())
        self.assertTrue(by_key["period"].isReadOnly())
        self.assertEqual(
            "4210", by_key["electricity.reading.night"].text()
        )
        self.assertFalse(by_key["electricity.reading.day"].isEnabled())
        self.assertEqual(
            "Період уже оплачено",
            by_key["electricity.reading.day"].toolTip(),
        )

    def test_submit_preserves_fixed_period_mode_and_raw_values(self):
        period = self.form.findChild(QLineEdit, "period")
        night = self.form.findChild(
            QLineEdit, "electricity.reading.night"
        )
        quantity = self.form.findChild(
            QLineEdit, "gas_dist.quantity.distribution"
        )
        assert period is not None and night is not None and quantity is not None
        period.setText("2099-01")
        night.setText("5311,5")
        quantity.setText("70.66")
        submit = self.form.findChild(QPushButton, "period-submit")
        assert submit is not None
        submit.click()

        self.assertEqual(1, len(self.submissions))
        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertIs(PeriodFormMode.AMEND, command.mode)
        self.assertEqual({
            "electricity.reading.night": "5311,5",
            "electricity.reading.day": "10450",
            "gas_dist.quantity.distribution": "70.66",
        }, dict(command.values))

    def test_create_mode_and_field_aware_focus(self):
        create = QtPeriodForm(
            period_form(PeriodFormMode.CREATE, "2026-07"),
            self.submissions.append,
        )
        create.show()
        self.application.processEvents()
        try:
            self.assertTrue(
                create.focus_field("gas_dist.quantity.distribution")
            )
            self.assertFalse(
                create.focus_field("electricity.reading.day")
            )
            self.assertFalse(create.focus_field("unknown"))
            submit = create.findChild(QPushButton, "period-submit")
            assert submit is not None
            submit.click()
            self.assertEqual("2026-07", self.submissions[0].period)
            self.assertIs(PeriodFormMode.CREATE, self.submissions[0].mode)
        finally:
            create.close()
            create.deleteLater()

    def test_duplicate_field_keys_fail_before_render(self):
        source = period_form()
        invalid = PeriodForm(
            source.period,
            source.mode,
            (
                source.groups[0],
                UtilityFieldGroup(
                    "duplicate",
                    "Дублікат",
                    (source.groups[0].fields[0],),
                    True,
                ),
            ),
        )
        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            QtPeriodForm(invalid, self.submissions.append)


if __name__ == "__main__":
    unittest.main()
