# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    DecimalField,
    PeriodForm,
    PeriodFormMode,
    UtilityFieldGroup,
)
from ui.period_form import GtkPeriodForm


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


def period_form():
    return PeriodForm(
        period="2026-06",
        mode=PeriodFormMode.AMEND,
        groups=(
            UtilityFieldGroup(
                service_key="electricity",
                title="Електрика",
                fields=(
                    DecimalField(
                        "electricity.reading.night",
                        "Ніч",
                        "кВт·год",
                        Decimal("4210"),
                        True,
                        True,
                    ),
                    DecimalField(
                        "electricity.reading.day",
                        "День",
                        "кВт·год",
                        Decimal("10450"),
                        True,
                        False,
                        "Період уже оплачено",
                    ),
                ),
                can_edit=True,
            ),
            UtilityFieldGroup(
                service_key="gas_dist",
                title="Газ (Розподіл)",
                fields=(
                    DecimalField(
                        "gas_dist.quantity.distribution",
                        "Розподіл",
                        "м³",
                        None,
                        True,
                        True,
                    ),
                ),
                can_edit=True,
            ),
        ),
    )


class GtkPeriodFormConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.submissions = []
        self.cancel_count = 0
        self.form = GtkPeriodForm(
            period_form(),
            self.submissions.append,
            self._cancel,
        )
        self.window = Gtk.Window()
        self.window.set_child(self.form.widget)
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass

    def tearDown(self):
        self.window.destroy()

    def _cancel(self):
        self.cancel_count += 1

    def test_dynamic_groups_values_readonly_and_styles_are_rendered(self):
        text = {label.get_text() for label in labels(self.form.widget)}
        self.assertTrue({
            "Період (РРРР-ММ):",
            "Електрика",
            "Ніч (кВт·год):",
            "День (кВт·год):",
            "Газ (Розподіл)",
            "Розподіл (м³):",
        }.issubset(text))

        form_entries = entries(self.form.widget)
        self.assertEqual(
            ["2026-06", "4210", "10450", ""],
            [entry.get_text() for entry in form_entries],
        )
        self.assertFalse(form_entries[0].get_sensitive())
        self.assertTrue(form_entries[1].get_sensitive())
        self.assertFalse(form_entries[2].get_sensitive())
        self.assertEqual(
            "Період уже оплачено",
            form_entries[2].get_tooltip_text(),
        )
        self.assertTrue(
            buttons(self.form.widget, "Зберегти")[0]
            .has_css_class("btn-primary")
        )

    def test_submit_preserves_mode_period_and_all_raw_field_values(self):
        form_entries = entries(self.form.widget)
        form_entries[0].set_text("2099-01")
        form_entries[1].set_text("5311,5")
        form_entries[3].set_text("70.66")

        buttons(self.form.widget, "Зберегти")[0].emit("clicked")

        self.assertEqual(1, len(self.submissions))
        command = self.submissions[0]
        self.assertEqual("2026-06", command.period)
        self.assertIs(PeriodFormMode.AMEND, command.mode)
        self.assertEqual({
            "electricity.reading.night": "5311,5",
            "electricity.reading.day": "10450",
            "gas_dist.quantity.distribution": "70.66",
        }, dict(command.values))

    def test_create_form_preserves_its_default_period_and_mode(self):
        form = period_form()
        create_form = PeriodForm(
            period="2026-07",
            mode=PeriodFormMode.CREATE,
            groups=form.groups,
        )
        submissions = []
        widget = GtkPeriodForm(create_form, submissions.append, self._cancel)

        buttons(widget.widget, "Зберегти")[0].emit("clicked")

        self.assertEqual(1, len(submissions))
        self.assertEqual("2026-07", submissions[0].period)
        self.assertIs(PeriodFormMode.CREATE, submissions[0].mode)
        self.assertFalse(entries(widget.widget)[0].get_sensitive())

    def test_cancel_and_real_validation_focus_callbacks(self):
        buttons(self.form.widget, "Скасувати")[0].emit("clicked")
        self.assertEqual(1, self.cancel_count)

        self.assertTrue(
            self.form.focus_field("gas_dist.quantity.distribution")
        )
        while GLib.MainContext.default().iteration(False):
            pass
        focused = self.window.get_focus()
        self.assertTrue(
            focused.is_ancestor(entries(self.form.widget)[3])
        )
        self.assertFalse(
            self.form.focus_field("electricity.reading.day")
        )
        self.assertFalse(self.form.focus_field("unknown"))

    def test_duplicate_field_keys_fail_before_render(self):
        form = period_form()
        invalid = PeriodForm(
            period=form.period,
            mode=form.mode,
            groups=(
                form.groups[0],
                UtilityFieldGroup(
                    "duplicate",
                    "Дублікат",
                    (form.groups[0].fields[0],),
                    True,
                ),
            ),
        )

        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            GtkPeriodForm(invalid, self.submissions.append, self._cancel)


if __name__ == "__main__":
    unittest.main()
