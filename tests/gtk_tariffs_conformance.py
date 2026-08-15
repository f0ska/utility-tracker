# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    DecimalField,
    DesktopWorkflowError,
    QuantityDefaultsForm,
    TariffForm,
    TariffGroup,
)
from tests.parity.settings_form_cases import tariff_form
from ui.tariffs import GtkTariffs


class StubTariffWorkflow:
    def __init__(self, form):
        self.form = form

    def tariff_form(self, effective_date=None, account_key=None):
        return self.form

    def quantity_defaults_form(self):
        return QuantityDefaultsForm((DecimalField(
            "quantity.default", "Типовий обсяг", "м³", Decimal("70"), True, True,
        ),))


class RecordingTariffCallbacks:
    def __init__(self):
        self.commands = []

    def submit_tariff_form(self, command):
        self.commands.append(command)

    def submit_quantity_defaults_form(self, command):
        self.commands.append(command)

    def report_tariff_error(self, error: DesktopWorkflowError) -> None:
        pass


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def entries(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Entry)
    ]


def effective_date_entry(widget):
    return next((entry for entry in entries(widget)
                 if entry.get_name() == "tariff-effective-date"), None)


def tariff_value_entries(widget):
    return [entry for entry in entries(widget)
            if entry is not effective_date_entry(widget)]


def buttons(widget, label):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
        and child.get_label() == label
    ]


class GtkTariffsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = StubTariffWorkflow(tariff_form())
        self.callbacks = RecordingTariffCallbacks()
        self.tariffs = GtkTariffs(self.workflow, self.callbacks)
        self.tariffs.refresh()
        self.window = Gtk.Window()
        self.window.set_child(self.tariffs.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def test_form_renders_labels_initial_values_and_save_style(self):
        text = {label.get_text() for label in labels(self.tariffs.widget)}
        self.assertTrue({
            "Налаштування тарифів",
            "Газ (грн/м³):",
            "Площа (м²):",
            "Старий тариф (грн):",
        }.issubset(text))
        form_entries = tariff_value_entries(self.tariffs.widget)
        self.assertEqual(["7.95689", "", "3.00"], [
            entry.get_text() for entry in form_entries
        ])
        self.assertFalse(form_entries[2].get_sensitive())
        self.assertEqual(
            "Поле заблоковане",
            form_entries[2].get_tooltip_text(),
        )
        save = buttons(self.tariffs.widget, "Зберегти тарифи")[0]
        self.assertTrue(save.has_css_class("btn-primary"))

    def test_save_emits_raw_values_with_original_baseline_and_period(self):
        form_entries = tariff_value_entries(self.tariffs.widget)
        form_entries[0].set_text("8,10")
        form_entries[1].set_text("52.4")

        buttons(self.tariffs.widget, "Зберегти тарифи")[0].emit("clicked")

        self.assertEqual(1, len(self.callbacks.commands))
        command = self.callbacks.commands[0]
        self.assertEqual("2026-07", command.effective_period)
        self.assertEqual({
            "gas.rate": "8,10",
            "hoa.area": "52.4",
            "legacy.locked": "3.00",
        }, dict(command.values))
        self.assertEqual({
            "gas.rate": Decimal("7.95689"),
            "hoa.area": None,
            "legacy.locked": Decimal("3.00"),
        }, dict(command.baseline))

    def test_validation_focus_maps_only_known_field_keys(self):
        self.assertTrue(self.tariffs.focus_field("gas.rate"))
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertTrue(
            self.window.get_focus().is_ancestor(
                tariff_value_entries(self.tariffs.widget)[0],
            ),
        )
        self.assertFalse(self.tariffs.focus_field("legacy.locked"))
        self.assertFalse(self.tariffs.focus_field("unknown"))

    def test_invalid_refresh_keeps_the_previous_form_intact(self):
        form = tariff_form()
        self.workflow.form = TariffForm(
            form.effective_period,
            (form.fields[0], form.fields[0]),
        )

        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            self.tariffs.refresh()

        text = {label.get_text() for label in labels(self.tariffs.widget)}
        self.assertIn("Площа (м²):", text)

    def test_group_date_reload_and_quantity_editor_use_separate_commands(self):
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
            return TariffForm(effective_date or "2026-06-01", (
                DecimalField("rate.water", "Вода", "грн/м³", Decimal("11"), True, True),
            ))
        self.workflow.tariff_form = form_for_date
        self.tariffs.refresh()
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        date = effective_date_entry(self.tariffs.widget)
        assert date is not None
        rate_entry = tariff_value_entries(self.tariffs.widget)[0]
        self.assertEqual("2026-06-01", date.get_text())
        rate_entry.set_text("99")
        date.set_text("2026-06-02")
        date.emit("activate")
        self.assertEqual("11", tariff_value_entries(self.tariffs.widget)[0].get_text())
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        self.tariffs.refresh()
        buttons(self.tariffs.widget, "Змінити обсяг")[0].emit("clicked")
        self.assertIsNone(effective_date_entry(self.tariffs.widget))
        buttons(self.tariffs.widget, "Зберегти обсяг")[0].emit("clicked")
        self.assertFalse(hasattr(self.callbacks.commands[-1], "effective_date"))

    def test_save_with_unapplied_date_reload_discards_stale_values(self):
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
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        date = effective_date_entry(self.tariffs.widget)
        assert date is not None
        rate_entry = tariff_value_entries(self.tariffs.widget)[0]
        date.set_text("2026-06-02")
        rate_entry.set_text("99")

        buttons(self.tariffs.widget, "Зберегти тарифи")[0].emit("clicked")

        self.assertEqual([], self.callbacks.commands)
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        self.assertEqual("11", tariff_value_entries(self.tariffs.widget)[0].get_text())
        tariff_value_entries(self.tariffs.widget)[0].set_text("12")
        buttons(self.tariffs.widget, "Зберегти тарифи")[0].emit("clicked")
        self.assertEqual("2026-06-02", self.callbacks.commands[0].effective_date)
        self.assertEqual(Decimal("11"), self.callbacks.commands[0].baseline["rate.water"])


if __name__ == "__main__":
    unittest.main()
