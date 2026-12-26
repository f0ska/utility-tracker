# pyright: reportMissingImports=false

import tempfile
import unittest
from decimal import Decimal
from inspect import getsource
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop.contract import (
    ExportArtifact,
)
from composition.gtk_application import UtilityTrackerApp
from composition.launch import WorkspaceLaunch
from gtk_ui.shell_effects import GtkShellEffects


class RecordingClipboard:
    def __init__(self):
        self.values = []

    def set(self, value):
        self.values.append(value)


class RecordingWorkbook:
    def __init__(self, error=None):
        self.paths = []
        self.error = error

    def save(self, filename):
        self.paths.append(filename)
        if self.error:
            raise self.error
        Path(filename).write_text("workbook", encoding="utf-8")


class SelectedFile:
    def __init__(self, path):
        self._path = path

    def get_path(self):
        return self._path


class RecordingFileDialog:
    def __init__(self, selected=None, error=None):
        self.selected = selected
        self.error = error
        self.title = None
        self.filters = None
        self.initial_name = None
        self.parent = None

    def set_title(self, title):
        self.title = title

    def set_filters(self, filters):
        self.filters = filters

    def set_initial_name(self, name):
        self.initial_name = name

    def save(self, parent, _cancellable, callback):
        self.parent = parent
        callback(self, object())

    def save_finish(self, _result):
        if self.error:
            raise self.error
        return self.selected


class BrokenFileDialog(RecordingFileDialog):
    def set_title(self, title):
        raise RuntimeError("dialog backend unavailable")


class TestableShellEffects(GtkShellEffects):
    def __init__(self, dialog, clipboard, on_success, on_error):
        super().__init__(on_success, on_error)
        self.dialog = dialog
        self.clipboard = clipboard

    def _new_file_dialog(self):
        return self.dialog

    def _clipboard(self):
        return self.clipboard


def dialog_error(code, message):
    return GLib.Error.new_literal(
        Gtk.dialog_error_quark(),
        message,
        code,
    )


class GtkShellEffectsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.successes = []
        self.errors = []
        self.clipboard = RecordingClipboard()
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.parent = Gtk.Window(default_width=1024, default_height=700)

    def tearDown(self):
        self.parent.destroy()
        self.temporary_directory.cleanup()

    def effects(self, dialog):
        return TestableShellEffects(
            dialog,
            self.clipboard,
            lambda title, message: self.successes.append((title, message)),
            lambda title, message: self.errors.append((title, message)),
        )

    def test_native_acknowledgements_follow_shell_outcomes(self):
        from gi.repository import Adw

        from app_logging import APP_LOGGER_NAME
        from composition import DesktopApplication
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        from tests.gtk_layout_polish_conformance import bounds, capture, descendants
        from tests.parity.household_cases import HouseholdCases

        fixture = HouseholdCases()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        app = UtilityTrackerApp(WorkspaceLaunch(desktop=DesktopApplication(fixture.workflow)))
        app.win = self.parent
        self.parent.present()
        display = self.parent.get_display()
        install_application_styles(display)
        manager = Adw.StyleManager.get_for_display(display)
        self.addCleanup(manager.set_color_scheme, manager.get_color_scheme())

        exported = self.directory / "report.xlsx"
        artifact = ExportArtifact(RecordingWorkbook(), "report.xlsx")
        chooser = RecordingFileDialog(selected=SelectedFile(str(exported)))
        log = str(self.directory / "app.log")

        def open_log():
            with (patch("app_logging.get_log_path", return_value=log),
                  patch("gtk_ui.navigation.Gio.AppInfo.launch_default_for_uri", side_effect=OSError)):
                app.open_log()

        def export():
            with patch.object(app.effects, "_new_file_dialog", return_value=chooser):
                app.effects.save_export(self.parent, artifact)

        def error():
            with self.assertLogs(APP_LOGGER_NAME, level="ERROR"):
                app.show_error_dialog("Помилка", "Некоректні дані", transient_for=self.parent)

        for scheme, fills in (
            (Adw.ColorScheme.FORCE_LIGHT, ((231, 240, 245), (231, 241, 235), (247, 233, 234))),
            (Adw.ColorScheme.FORCE_DARK, ((40, 61, 73), (37, 61, 50), (72, 45, 52))),
        ):
            manager.set_color_scheme(scheme)
            for (open_dialog, title, message), fill in zip((
                (open_log, "Журнал", f"Файл журналу:\n{log}"),
                (export, "Успішно", f"Звіт успішно експортовано в файл:\n{exported}"),
                (error, "Помилка", "❌ Некоректні дані"),
            ), fills):
                with self.subTest(scheme=scheme, title=title):
                    previous = set(cast(Any, Gtk.Window).get_toplevels())
                    open_dialog()
                    dialog, = set(cast(Any, Gtk.Window).get_toplevels()) - previous
                    self.addCleanup(dialog.destroy)
                    settle()
                    self.assertEqual(title, dialog.get_title())
                    self.assertIs(self.parent, dialog.get_transient_for())
                    widgets = list(descendants(dialog))
                    label, = (widget for widget in widgets
                              if isinstance(widget, Gtk.Label) and widget.get_text() == message)
                    self.assertTrue(label.get_wrap())
                    x, y, _, height = map(round, bounds(label, dialog))
                    self.assertEqual(fill, capture(dialog, f"acknowledgement-{title}").getpixel((x + 3, y + height // 2)))
                    ok, = (widget for widget in widgets if isinstance(widget, Gtk.Button) and widget.get_label() == "OK")
                    ok.emit("clicked")
                    self.assertFalse(dialog.get_visible())

    def test_main_window_declares_desktop_default_and_hard_minimum(self):
        """The GTK shell supports a 1024×700 desktop client, preferring 1200×800."""
        source = getsource(UtilityTrackerApp.do_activate)
        self.assertIn("set_default_size(1200, 800)", source)
        self.assertIn("set_size_request(1024, 700)", source)

    def test_retained_amount_copy_reports_effect_outcome(self):
        shell = SimpleNamespace(
            _validate_retained_context=Mock(return_value=True),
            copy_amount=Mock(), show_error_dialog=Mock(),
        )
        amount = Decimal("12.34")
        self.assertIs(UtilityTrackerApp.copy_retained_amount(cast(Any, shell), amount, None), True)
        shell.copy_amount.assert_called_once_with(amount)
        shell._validate_retained_context.return_value = False
        shell.copy_amount.reset_mock()
        self.assertIs(UtilityTrackerApp.copy_retained_amount(cast(Any, shell), amount, None), False)
        shell.copy_amount.assert_not_called()
        shell._validate_retained_context.return_value = True
        shell.copy_amount.side_effect = RuntimeError("clipboard unavailable")
        self.assertIs(UtilityTrackerApp.copy_retained_amount(cast(Any, shell), amount, None), False)
        shell.show_error_dialog.assert_called_once_with("Помилка", "Не вдалося скопіювати суму")

    def test_copy_preserves_exact_text(self):
        effects = self.effects(RecordingFileDialog())

        effects.copy("10000000000001 4210 10450")

        self.assertEqual(
            ["10000000000001 4210 10450"],
            self.clipboard.values,
        )

    def test_export_configures_chooser_normalizes_extension_and_saves(self):
        workbook = RecordingWorkbook()
        artifact = ExportArtifact(workbook, "Комуналка.xlsx")
        destination = self.directory / "report"
        dialog = RecordingFileDialog(SelectedFile(str(destination)))

        self.effects(dialog).save_export(self.parent, artifact)

        self.assertEqual("Зберегти звіт Excel", dialog.title)
        self.assertEqual("Комуналка.xlsx", dialog.initial_name)
        self.assertIs(self.parent, dialog.parent)
        self.assertIsNotNone(dialog.filters)
        self.assertEqual(1, len(workbook.paths))
        self.assertNotEqual(destination.with_suffix(".xlsx"), workbook.paths[0])
        self.assertEqual(
            "workbook",
            destination.with_suffix(".xlsx").read_text(encoding="utf-8"),
        )
        self.assertEqual(1, len(self.successes))
        self.assertIn(str(destination.with_suffix(".xlsx")), self.successes[0][1])
        self.assertEqual([], self.errors)

    def test_existing_xlsx_extension_is_case_insensitive(self):
        workbook = RecordingWorkbook()
        artifact = ExportArtifact(workbook, "Комуналка.xlsx")
        destination = self.directory / "report.XLSX"
        dialog = RecordingFileDialog(SelectedFile(str(destination)))

        self.effects(dialog).save_export(self.parent, artifact)

        self.assertTrue(destination.exists())

    def test_cancel_and_dismiss_are_silent(self):
        for code in (
            Gtk.DialogError.CANCELLED,
            Gtk.DialogError.DISMISSED,
        ):
            with self.subTest(code=code):
                dialog = RecordingFileDialog(
                    error=dialog_error(code, "closed"),
                )
                self.effects(dialog).save_export(
                    self.parent,
                    ExportArtifact(RecordingWorkbook(), "report.xlsx"),
                )

        self.assertEqual([], self.successes)
        self.assertEqual([], self.errors)

    def test_chooser_failure_is_reported(self):
        dialog = RecordingFileDialog(
            error=dialog_error(Gtk.DialogError.FAILED, "portal unavailable"),
        )

        self.effects(dialog).save_export(
            self.parent,
            ExportArtifact(RecordingWorkbook(), "report.xlsx"),
        )

        self.assertEqual([], self.successes)
        self.assertEqual(1, len(self.errors))
        self.assertIn("portal unavailable", self.errors[0][1])

    def test_chooser_setup_failure_is_reported(self):
        self.effects(BrokenFileDialog()).save_export(
            self.parent,
            ExportArtifact(RecordingWorkbook(), "report.xlsx"),
        )

        self.assertEqual([], self.successes)
        self.assertEqual(1, len(self.errors))
        self.assertIn("dialog backend unavailable", self.errors[0][1])

    def test_remote_destination_is_rejected(self):
        dialog = RecordingFileDialog(SelectedFile(None))

        self.effects(dialog).save_export(
            self.parent,
            ExportArtifact(RecordingWorkbook(), "report.xlsx"),
        )

        self.assertEqual([], self.successes)
        self.assertEqual(1, len(self.errors))
        self.assertIn("локальний файл", self.errors[0][1])

    def test_workbook_failure_is_reported_without_success(self):
        workbook = RecordingWorkbook(OSError("disk full"))
        destination = self.directory / "report.xlsx"
        destination.write_text("original", encoding="utf-8")
        dialog = RecordingFileDialog(SelectedFile(str(destination)))

        self.effects(dialog).save_export(
            self.parent,
            ExportArtifact(workbook, "report.xlsx"),
        )

        self.assertEqual([], self.successes)
        self.assertEqual(1, len(self.errors))
        self.assertIn("disk full", self.errors[0][1])
        self.assertEqual(
            "original",
            destination.read_text(encoding="utf-8"),
        )
        self.assertEqual(
            [],
            list(self.directory.glob(".report-*.xlsx")),
        )


if __name__ == "__main__":
    unittest.main()
