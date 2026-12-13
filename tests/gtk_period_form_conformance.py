# pyright: reportMissingImports=false

import unittest
from decimal import Decimal

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import (
    DecimalField,
    PeriodForm,
    PeriodFormMode,
    UtilityFieldGroup,
)
from gtk_ui.period_form import GtkPeriodForm
from tests.parity.period_form_cases import period_form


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

    def test_real_household_projection_renders_and_submits_keys(self):
        from datetime import datetime

        from application.composition import build_desktop_workflow
        from tests.test_household_periods import HouseholdFixture

        fixture = HouseholdFixture()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.install(fixture.a, 'a')
        workflow = build_desktop_workflow(fixture.store.connection_factory, clock=lambda: datetime(2026, 2, 21))
        workflow.select_household(fixture.a)
        projection = workflow.period_form('2026-01')
        submitted = []
        form = GtkPeriodForm(projection, submitted.append, lambda: None)
        text = [label.get_text() for label in labels(form.widget)]
        self.assertIn('Water', text)
        self.assertIn('Вода (м³):', text)
        self.assertEqual({'stream.a.2026-01.main'}, set(form._entries))
        form._entries['stream.a.2026-01.main'].set_text('110')
        buttons(form.widget, 'Зберегти')[0].emit('clicked')
        self.assertEqual({'stream.a.2026-01.main': '110'}, submitted[0].values)

    def test_repeated_lock_hints_are_deduplicated_but_tooltips_survive(self):
        from dataclasses import replace
        base = period_form()
        original = base.groups[0]
        fields = tuple(replace(field, editable=False, lock_reason='Shared lock') for field in original.fields)
        fields += (replace(fields[0], key='distinct', lock_reason='Distinct lock'),)
        group = replace(original, fields=fields, can_edit=False, reading_status='Shared lock')
        form = GtkPeriodForm(replace(base, groups=(group,)), lambda command: None, lambda: None)
        text = [label.get_text() for label in labels(form.widget)]
        self.assertEqual(1, text.count('Shared lock'))
        self.assertEqual(1, text.count('Distinct lock'))
        self.assertEqual(['Shared lock', 'Shared lock', 'Distinct lock'],
                         [form._entries[field.key].get_tooltip_text() for field in fields])
        self.assertTrue(all(not form._entries[field.key].get_sensitive() for field in fields))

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

    def test_modal_readings_use_shared_gutters_and_do_not_push_fields_to_the_edge(self):
        """Reading labels and fields must form a compact column within the modal."""
        self.assertEqual(20, self.form._page.body.get_margin_start())
        self.assertEqual(20, self.form._page.body.get_margin_end())
        self.assertTrue(all(entry.get_parent().get_first_child().get_text() for entry in entries(self.form.widget)))
        action_row = next(w for w in descendants(self.form.widget) if w.has_css_class('form-actions'))
        self.assertGreaterEqual(action_row.get_margin_top(), 16)

    def test_readings_modal_fits_the_desktop_dialog_width_with_actions_and_error_room(self):
        """The populated readings form leaves room for validation text above its actions."""
        minimum_width, natural_width, _minimum_baseline, _natural_baseline = (
            self.form.widget.measure(Gtk.Orientation.HORIZONTAL, -1)
        )
        self.assertLessEqual(minimum_width, 450)
        self.assertLessEqual(natural_width, 450)
        actions = next(
            child for child in descendants(self.form.widget)
            if child.has_css_class("form-actions") and buttons(child, "Зберегти")
        )
        self.assertLessEqual(actions.measure(Gtk.Orientation.HORIZONTAL, -1)[1], 410)

    def test_production_shaped_readings_modal_keeps_all_fields_focus_and_actions_reachable(self):
        """The full utility reading set fits the 450px desktop modal without clipping."""
        form = PeriodForm(
            period="2026-07",
            mode=PeriodFormMode.CREATE,
            groups=(
                UtilityFieldGroup("electricity", "Електрика", (
                    DecimalField("electricity.night", "Ніч", "кВт·год", Decimal("4290"), True, True),
                    DecimalField("electricity.day", "День", "кВт·год", Decimal("10700"), True, True),
                ), True),
                UtilityFieldGroup("gas_supply", "Газ (Споживання)", (
                    DecimalField("gas.supply", "Показник лічильника споживання", "м³", Decimal("1875"), True, True),
                ), True),
                UtilityFieldGroup("gas_dist", "Газ (Розподіл)", (
                    DecimalField("gas.distribution", "Розподіл", "м³", Decimal("70.66"), True, True),
                ), True),
                UtilityFieldGroup("water", "Водоканал", (
                    DecimalField("water.reading", "Показник лічильника водопостачання", "м³", Decimal("284"), True, True),
                ), True),
            ),
        )
        modal = GtkPeriodForm(form, self.submissions.append, self._cancel)
        window = Gtk.Window()
        window.set_child(modal.widget)
        window.set_size_request(450, 700)  # type: ignore[reportAttributeAccessIssue]
        window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        modal.widget.allocate(450, 700, -1, None)
        self.assertTrue(modal.focus_field("water.reading"))
        for control in (*entries(modal.widget), *buttons(modal.widget, "Зберегти"), *buttons(modal.widget, "Скасувати")):
            visible, bounds = control.compute_bounds(modal.widget)
            self.assertTrue(visible)
            self.assertGreaterEqual(bounds.get_x(), 0)
            self.assertLessEqual(bounds.get_x() + bounds.get_width(), modal.widget.get_width())
            control.grab_focus()
            while GLib.MainContext.default().iteration(False):
                pass
            # Native rows require vertical scrolling; each control remains focusable.
            self.assertTrue(control.get_root() is window)
        window.destroy()


if __name__ == "__main__":
    unittest.main()
