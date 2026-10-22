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
from ui.form_style import Adw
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

    def test_edit_opens_transient_modal_and_preserves_mounted_overview(self):
        overview = self.tariffs.widget.get_child()
        buttons(self.editor_widget, "Змінити")[0].emit("clicked")
        editor = self.tariffs.active_editor
        self.assertIsNotNone(editor)
        assert editor is not None
        self.assertIs(overview, self.tariffs.widget.get_child())
        self.assertIs(self.window, editor.window.get_transient_for())
        self.assertTrue(editor.window.get_modal())
        self.assertEqual(450, editor.window.get_default_size()[0])
        self.assertEqual([], entries(self.tariffs.widget))
        self.assertTrue(entries(editor.window))
        buttons(editor.window, "Скасувати")[0].emit("clicked")
        self.assertIsNone(self.tariffs.active_editor)
        self.assertEqual([], self.callbacks.commands)

    def capture_editor(self, name):
        import os
        import subprocess
        from pathlib import Path

        from tests.gtk_form_style_conformance import settle
        capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
        if capture:
            settle()
            subprocess.run(['import', '-window', 'root', str(Path(capture, name + '-with-overview.png'))], check=True)

    @property
    def editor_widget(self):
        editor = self.tariffs.active_editor
        return editor.window if editor is not None else self.tariffs.widget

    def _present_in_shell(self, shell_width):
        page = self.tariffs.widget
        parent = page.get_parent()
        if parent is self.window:
            self.window.set_child(None)
        elif parent is not None:
            parent.remove(page)
        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar = Gtk.Box()
        sidebar.set_size_request(200, -1)
        shell.append(sidebar)
        main = Gtk.Box()
        main.set_hexpand(True)
        main.append(page)
        shell.append(main)
        self.window.set_child(shell)
        self.window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        shell.allocate(shell_width, 700, -1, None)
        return main

    def test_form_renders_labels_initial_values_and_save_style(self):
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        text = {label.get_text() for label in labels(self.editor_widget)}
        self.assertTrue({
            "Тарифи",
            "Газ (грн/м³):",
            "Площа (м²):",
            "Старий тариф (грн):",
        }.issubset(text))
        form_entries = tariff_value_entries(self.editor_widget)
        self.assertEqual(["7.95689", "", "3.00"], [
            entry.get_text() for entry in form_entries
        ])
        self.assertFalse(form_entries[2].get_sensitive())
        self.assertEqual(
            "Поле заблоковане",
            form_entries[2].get_tooltip_text(),
        )
        save = buttons(self.editor_widget, "Зберегти тарифи")[0]
        self.assertTrue(save.has_css_class("btn-primary"))

    def test_save_emits_raw_values_with_original_baseline_and_period(self):
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        form_entries = tariff_value_entries(self.editor_widget)
        form_entries[0].set_text("8,10")
        form_entries[1].set_text("52.4")

        buttons(self.editor_widget, "Зберегти тарифи")[0].emit("clicked")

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
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        self.assertTrue(self.tariffs.focus_field("gas.rate"))
        while GLib.MainContext.default().iteration(False):
            pass
        assert self.tariffs.active_editor is not None
        self.assertTrue(
            self.tariffs.active_editor.window.get_focus().is_ancestor(
                tariff_value_entries(self.editor_widget)[0],
            ),
        )
        self.assertFalse(self.tariffs.focus_field("legacy.locked"))
        self.assertFalse(self.tariffs.focus_field("unknown"))

    def test_invalid_refresh_keeps_the_previous_form_intact(self):
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        form = tariff_form()
        self.workflow.form = TariffForm(
            form.effective_period,
            (form.fields[0], form.fields[0]),
        )

        with self.assertRaisesRegex(ValueError, "duplicate field keys"):
            self.tariffs.refresh()

        text = {label.get_text() for label in labels(self.editor_widget)}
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
        buttons(self.editor_widget, "Змінити")[0].emit("clicked")
        self.capture_editor("legacy-tariff-rate")
        date = effective_date_entry(self.editor_widget)
        assert date is not None
        rate_entry = tariff_value_entries(self.editor_widget)[0]
        self.assertEqual("2026-06-01", date.get_text())
        rate_entry.set_text("99")
        date.set_text("2026-06-02")
        date.emit("activate")
        self.assertEqual("11", tariff_value_entries(self.editor_widget)[0].get_text())
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        self.tariffs.complete_editor(self.tariffs.active_editor)
        self.tariffs.refresh()
        buttons(self.editor_widget, "Змінити обсяг")[0].emit("clicked")
        self.capture_editor("legacy-quantity-default")
        self.assertIsNone(effective_date_entry(self.editor_widget))
        buttons(self.editor_widget, "Зберегти обсяг")[0].emit("clicked")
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
        buttons(self.editor_widget, "Змінити")[0].emit("clicked")
        date = effective_date_entry(self.editor_widget)
        assert date is not None
        rate_entry = tariff_value_entries(self.editor_widget)[0]
        date.set_text("2026-06-02")
        rate_entry.set_text("99")

        buttons(self.editor_widget, "Зберегти тарифи")[0].emit("clicked")

        self.assertEqual([], self.callbacks.commands)
        self.assertEqual(("2026-06-02", "water"), calls[-1])
        self.assertEqual("11", tariff_value_entries(self.editor_widget)[0].get_text())
        tariff_value_entries(self.editor_widget)[0].set_text("12")
        buttons(self.editor_widget, "Зберегти тарифи")[0].emit("clicked")
        self.assertEqual("2026-06-02", self.callbacks.commands[0].effective_date)
        self.assertEqual(Decimal("11"), self.callbacks.commands[0].baseline["rate.water"])

    def test_group_overview_is_grouped_with_compact_actions(self):
        """Each tariff group needs a bounded visual unit, not loose full-width rows."""
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate,),
            (TariffGroup("water", "Вода", ("water",), (rate,)),),
        )
        self.tariffs.refresh()

        title = next(label for label in labels(self.editor_widget)
                     if label.get_text() == "Вода")
        section = title.get_parent()
        self.assertIsInstance(section, Gtk.Box)
        self.assertIsNot(section, self.tariffs._box)
        self.assertEqual(Gtk.Align.FILL, section.get_halign())
        self.assertTrue(section.get_hexpand())
        self.assertEqual(Gtk.Align.START, buttons(self.editor_widget, "Змінити")[0].get_halign())

    def test_desktop_overview_uses_an_equal_two_column_card_grid(self):
        """Tariff groups use both columns of the desktop client area."""
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        heat_rate = DecimalField("rate.heat", "Тепло", "грн/м³", Decimal("12"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate, heat_rate),
            (
                TariffGroup("water", "Вода", ("water",), (rate,)),
                TariffGroup("heat", "Тепло", ("heat",), (heat_rate,)),
            ),
        )
        self.tariffs.refresh()
        grid = next(
            widget for widget in descendants(self.editor_widget)
            if isinstance(widget, Gtk.Grid)
        )
        self.assertTrue(grid.get_column_homogeneous())
        self.assertGreaterEqual(grid.get_column_spacing(), 12)
        self.assertLessEqual(grid.get_column_spacing(), 24)

    def test_desktop_editor_uses_a_wide_single_row_field_grid(self):
        """A tariff editor reserves a stable desktop row for label and input."""
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate,),
            (TariffGroup("water", "Вода", ("water",), (rate,)),),
        )
        self.tariffs.refresh()
        buttons(self.editor_widget, "Змінити")[0].emit("clicked")
        self.assertTrue(any(isinstance(w, Adw.PreferencesGroup) for w in descendants(self.editor_widget)))
        assert self.tariffs.active_editor is not None
        self.assertEqual(760, self.tariffs.active_editor.page.clamp.get_maximum_size())
        self.assertTrue(all(entry.get_parent().get_first_child().get_text() for entry in entries(self.editor_widget)))

    def test_desktop_shell_allocates_overview_editor_and_actions_inside_main_pane(self):
        """Tariff overview and editor controls stay inside 824px and 1000px panes."""
        rate = DecimalField("rate.water", "Вода", "грн/м³", Decimal("10"), True, True)
        heat_rate = DecimalField("rate.heat", "Тепло", "грн/м³", Decimal("12"), True, True)
        self.workflow.form = TariffForm(
            "2026-06-01", (rate, heat_rate),
            (
                TariffGroup("water", "Вода", ("water",), (rate,)),
                TariffGroup("heat", "Тепло", ("heat",), (heat_rate,)),
            ),
        )
        self.tariffs.refresh()
        for shell_width in (1024, 1200):
            with self.subTest(mode="overview", shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.tariffs.widget.get_policy()[0])
                for button in buttons(self.editor_widget, "Змінити"):
                    visible, bounds = button.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())

        buttons(self.editor_widget, "Змінити")[0].emit("clicked")
        for shell_width in (1024, 1200):
            with self.subTest(mode="editor", shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                for control in (*tariff_value_entries(self.editor_widget), *buttons(self.editor_widget, "Зберегти тарифи")):
                    visible, bounds = control.compute_bounds(self.editor_widget)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), self.editor_widget.get_width())

    def test_refresh_and_reopen_preserve_live_editor_identity_and_raw_form(self):
        self.assertIsNone(self.tariffs.active_editor)
        self.tariffs.refresh_editor(None, "2026-07-01")
        self.assertIsNone(self.tariffs.active_editor)
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        editor = self.tariffs.active_editor
        assert editor is not None
        original = editor.form
        editor.entries["gas.rate"].set_text("  123,45  ")
        self.tariffs.refresh()
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        self.tariffs._open_quantity_defaults(None)
        self.tariffs.refresh_editor("different-account", "2026-07-02")
        self.assertIs(editor, self.tariffs.active_editor)
        self.assertIs(original, editor.form)
        self.assertEqual("  123,45  ", editor.entries["gas.rate"].get_text())
        editor.window.destroy()
        self.assertIsNone(self.tariffs.active_editor)
        self.assertFalse(self.tariffs.focus_field("gas.rate"))
        self.tariffs.refresh_editor(None, "2026-07-01")
        self.assertIsNone(self.tariffs.active_editor)

    def test_editor_escape_titlebar_and_parent_close_never_submit(self):
        from gi.repository import Gdk
        for action in ("escape", "close", "parent"):
            buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
            editor = self.tariffs.active_editor
            assert editor is not None
            if action == "escape":
                editor.window._on_key_pressed(None, Gdk.KEY_Escape, 0, 0)
            elif action == "close":
                editor.window.close()
            else:
                self.window.destroy()
            while GLib.MainContext.default().iteration(False):
                pass
            self.assertIsNone(self.tariffs.active_editor)
            self.assertEqual([], self.callbacks.commands)

    def test_modal_initial_and_constrained_geometry_for_compact_and_tall_fields(self):
        from tests.gtk_form_standardization_conformance import initial_modal_geometry
        from tests.gtk_form_style_conformance import settle

        for count in (3, 20):
            self.workflow.form = TariffForm("2026-07-01", tuple(
                DecimalField(f"rate.{index}", f"Long tariff caption {index}", "unit", Decimal("1"), True, True)
                for index in range(count)
            ))
            self.tariffs.refresh()
            overview = self.tariffs._box.get_first_child()
            buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
            editor = self.tariffs.active_editor
            assert editor is not None
            settle()
            self.assertIs(overview, self.tariffs._box.get_first_child())
            records = initial_modal_geometry(self, editor.window)
            self.assertTrue(records)
            self.assertTrue(records[0]['first_visible'])
            for width in (450, 760):
                editor.window.set_default_size(width, 500)
                settle()
                for entry in entries(editor.window):
                    ok, rect = entry.compute_bounds(editor.window)
                    self.assertTrue(ok)
                    self.assertGreater(rect.get_width(), 0)
                    self.assertGreaterEqual(rect.get_x(), 0)
                    self.assertLessEqual(rect.get_x() + rect.get_width(), editor.window.get_width())
                self.assertEqual(["Скасувати", "Зберегти тарифи"], [
                    button.get_label() for button in descendants(editor.window)
                    if isinstance(button, Gtk.Button) and button.get_parent().has_css_class("form-actions")
                ])
            buttons(editor.window, "Скасувати")[0].emit("clicked")
            self.assertEqual([], self.callbacks.commands)

    def test_closed_origin_signals_cannot_submit_or_overwrite_replacement(self):
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        old = self.tariffs.active_editor
        assert old is not None
        old_save = buttons(old.window, "Зберегти тарифи")[0]
        old_date = old.effective_date
        old.window.destroy()
        buttons(self.tariffs.widget, "Змінити")[0].emit("clicked")
        replacement = self.tariffs.active_editor
        assert replacement is not None
        original = replacement.form
        replacement.entries["gas.rate"].set_text("  123,45  ")
        old_save.emit("clicked")
        old_date.emit("activate")
        self.assertEqual([], self.callbacks.commands)
        self.assertIs(replacement, self.tariffs.active_editor)
        self.assertIs(original, replacement.form)
        self.assertEqual("  123,45  ", replacement.entries["gas.rate"].get_text())


if __name__ == "__main__":
    unittest.main()
