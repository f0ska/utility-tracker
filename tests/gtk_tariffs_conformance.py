# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import DecimalField, TariffForm
from ui.tariffs import GtkTariffs


class StubTariffWorkflow:
    def __init__(self, form):
        self.form = form

    def tariff_form(self):
        return self.form


class RecordingTariffCallbacks:
    def __init__(self):
        self.commands = []

    def submit_tariff_form(self, command):
        self.commands.append(command)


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


def buttons(widget, label):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
        and child.get_label() == label
    ]


def tariff_form():
    return TariffForm(
        "2026-07",
        (
            DecimalField(
                "gas.rate",
                "Газ",
                "грн/м³",
                Decimal("7.95689"),
                True,
                True,
            ),
            DecimalField(
                "hoa.area",
                "Площа",
                "м²",
                None,
                False,
                True,
            ),
            DecimalField(
                "legacy.locked",
                "Старий тариф",
                "грн",
                Decimal("3.00"),
                True,
                False,
                "Поле заблоковане",
            ),
        ),
    )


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
        form_entries = entries(self.tariffs.widget)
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
        form_entries = entries(self.tariffs.widget)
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
                entries(self.tariffs.widget)[0],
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


if __name__ == "__main__":
    unittest.main()
