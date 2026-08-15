import os
import unittest
from decimal import Decimal

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QDateEdit, QLabel, QLineEdit, QPushButton

from application.desktop_contract import (
    DecimalField,
    DesktopWorkflowError,
    QuantityDefaultsForm,
    RecalculationRequest,
    TariffForm,
    TariffGroup,
)
from qt_ui.bootstrap import create_qt_application
from qt_ui.tariffs import QtRecalculationPrompt, QtTariffs
from tests.parity.settings_form_cases import tariff_form


class StubWorkflow:
    def __init__(self):
        self.form = tariff_form()

    def tariff_form(self, effective_date=None, account_key=None):
        return self.form

    def quantity_defaults_form(self):
        return QuantityDefaultsForm((DecimalField(
            "quantity.default", "Типовий обсяг", "м³", Decimal("70"), True, True,
        ),))


class Callbacks:
    def __init__(self):
        self.commands = []

    def submit_tariff_form(self, command):
        self.commands.append(command)

    def submit_quantity_defaults_form(self, command):
        self.commands.append(command)

    def report_tariff_error(self, error: DesktopWorkflowError) -> None:
        pass


class QtTariffsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-tariffs-test"])

    def setUp(self):
        self.workflow = StubWorkflow()
        self.callbacks = Callbacks()
        self.tariffs = QtTariffs(self.workflow, self.callbacks)
        self.tariffs.refresh()
        self.tariffs.widget.show()
        self.application.processEvents()

    def tearDown(self):
        self.tariffs.widget.close()
        self.tariffs.widget.deleteLater()
        self.application.processEvents()

    def test_render_raw_submission_baseline_and_focus(self):
        labels = {
            label.text()
            for label in self.tariffs.widget.findChildren(QLabel)
        }
        self.assertTrue({
            "Налаштування тарифів",
            "Газ (грн/м³):",
            "Площа (м²):",
            "Старий тариф (грн):",
        }.issubset(labels))
        gas = self.tariffs.widget.findChild(QLineEdit, "gas.rate")
        area = self.tariffs.widget.findChild(QLineEdit, "hoa.area")
        locked = self.tariffs.widget.findChild(
            QLineEdit, "legacy.locked"
        )
        assert gas is not None and area is not None and locked is not None
        self.assertFalse(locked.isEnabled())
        self.assertEqual("Поле заблоковане", locked.toolTip())
        gas.setText("8,10")
        area.setText("52.4")
        self.assertTrue(self.tariffs.focus_field("gas.rate"))
        self.assertFalse(self.tariffs.focus_field("legacy.locked"))
        submit = self.tariffs.widget.findChild(
            QPushButton, "tariffs-submit"
        )
        assert submit is not None
        submit.click()
        command = self.callbacks.commands[0]
        self.assertEqual("2026-07", command.effective_period)
        self.assertEqual("8,10", command.values["gas.rate"])
        self.assertEqual({
            "gas.rate": Decimal("7.95689"),
            "hoa.area": None,
            "legacy.locked": Decimal("3.00"),
        }, dict(command.baseline))

    def test_invalid_refresh_keeps_previous_form(self):
        form = tariff_form()
        self.workflow.form = TariffForm(
            form.effective_period,
            (form.fields[0], form.fields[0]),
        )
        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            self.tariffs.refresh()
        self.assertIsNotNone(
            self.tariffs.widget.findChild(QLineEdit, "hoa.area")
        )

    def test_group_editor_date_reload_resets_values_and_quantity_editor_is_separate(self):
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate,), (TariffGroup("water", "Вода", ("water",), (rate,)),),
            (DecimalField("quantity.default", "Типовий обсяг", "м³", Decimal("70"), True, True),),
        )
        calls = []
        def form_for_date(effective_date=None, account_key=None):
            calls.append((effective_date, account_key))
            if effective_date is None and account_key is None:
                return self.workflow.form
            date = effective_date or "2026-06-01"
            return TariffForm(date, (DecimalField("rate.water", "Вода", "грн/м³", Decimal("11"), True, True),))
        self.workflow.tariff_form = form_for_date
        self.tariffs.refresh()
        self.tariffs.widget.findChildren(QPushButton)[0].click()
        date = self.tariffs.widget.findChild(QDateEdit, "tariff-effective-date")
        rate_entry = self.tariffs.widget.findChild(QLineEdit, "rate.water")
        assert date is not None and rate_entry is not None
        self.assertEqual("2026-06-01", date.date().toString("yyyy-MM-dd"))
        rate_entry.setText("99")
        date.setDate(date.date().addDays(1))
        self.application.processEvents()
        refreshed_rate = self.tariffs.widget.findChild(QLineEdit, "rate.water")
        assert refreshed_rate is not None
        self.assertEqual("11", refreshed_rate.text())
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        self.tariffs.refresh()
        edit_defaults = self.tariffs.widget.findChild(QPushButton, "quantity-defaults-edit")
        assert edit_defaults is not None
        edit_defaults.click()
        self.assertIsNone(self.tariffs.widget.findChild(QDateEdit, "tariff-effective-date"))
        self.assertIsNone(self.tariffs.widget.findChild(QLineEdit, "rate.water"))
        submit = self.tariffs.widget.findChild(QPushButton, "quantity-defaults-submit")
        assert submit is not None
        submit.click()
        self.assertFalse(hasattr(self.callbacks.commands[-1], "effective_date"))

    def test_save_with_changed_date_reloads_before_submitting(self):
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate,), (TariffGroup("water", "Вода", ("water",), (rate,)),),
        )
        calls = []
        def form_for_date(effective_date=None, account_key=None):
            calls.append((effective_date, account_key))
            if effective_date is None and account_key is None:
                return self.workflow.form
            return TariffForm(effective_date or "2026-06-01", (
                DecimalField("rate.water", "Вода", "грн/м³", Decimal("11"), True, True),
            ))
        self.workflow.tariff_form = form_for_date
        self.tariffs.refresh()
        self.tariffs.widget.findChildren(QPushButton)[0].click()
        date = self.tariffs.widget.findChild(QDateEdit, "tariff-effective-date")
        rate_entry = self.tariffs.widget.findChild(QLineEdit, "rate.water")
        assert date is not None and rate_entry is not None
        date.blockSignals(True)
        date.setDate(date.date().addDays(1))
        date.blockSignals(False)
        rate_entry.setText("99")

        submit = self.tariffs.widget.findChild(QPushButton, "tariffs-submit")
        assert submit is not None
        submit.click()

        self.assertEqual([], self.callbacks.commands)
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        refreshed_rate = self.tariffs.widget.findChild(QLineEdit, "rate.water")
        assert refreshed_rate is not None
        self.assertEqual("11", refreshed_rate.text())
        refreshed_rate = self.tariffs.widget.findChild(QLineEdit, "rate.water")
        assert refreshed_rate is not None
        refreshed_rate.setText("12")
        submit = self.tariffs.widget.findChild(QPushButton, "tariffs-submit")
        assert submit is not None
        submit.click()
        self.assertEqual("2026-06-02", self.callbacks.commands[0].effective_date)
        self.assertEqual(Decimal("11"), self.callbacks.commands[0].baseline["rate.water"])

    def test_recalculation_prompt_resolve_and_cancel_contract(self):
        request = RecalculationRequest(
            "token",
            "Зміна тарифів",
            "Перерахувати?",
            "Так, перерахувати",
            "Ні, тільки зберегти",
        )
        resolutions = []
        cancellations = []
        prompt = QtRecalculationPrompt(
            request,
            lambda value: resolutions.append(value) or True,
            lambda: cancellations.append("cancel"),
        )
        prompt.show()
        save_only = prompt.findChild(QPushButton, "save-only")
        assert save_only is not None
        save_only.click()
        self.assertEqual([False], resolutions)
        self.assertEqual([], cancellations)

        cancelled = QtRecalculationPrompt(
            request,
            lambda value: resolutions.append(value) or True,
            lambda: cancellations.append("cancel"),
        )
        cancelled.reject()
        cancelled.reject()
        self.assertEqual(["cancel"], cancellations)


if __name__ == "__main__":
    unittest.main()
