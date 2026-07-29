import os
import unittest
from decimal import Decimal

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton

from application.desktop_contract import RecalculationRequest, TariffForm
from qt_ui.bootstrap import create_qt_application
from qt_ui.tariffs import QtRecalculationPrompt, QtTariffs
from tests.parity.settings_form_cases import tariff_form


class StubWorkflow:
    def __init__(self):
        self.form = tariff_form()

    def tariff_form(self):
        return self.form


class Callbacks:
    def __init__(self):
        self.commands = []

    def submit_tariff_form(self, command):
        self.commands.append(command)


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
