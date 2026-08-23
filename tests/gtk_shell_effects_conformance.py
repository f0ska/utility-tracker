# pyright: reportMissingImports=false

import tempfile
import unittest
from inspect import getsource
from pathlib import Path
from typing import Any, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from app_gtk import UtilityTrackerApp
from application.desktop_contract import (
    ExportArtifact,
    MutationResult,
    RefreshTarget,
    TariffRefreshContext,
)
from ui.shell_effects import GtkShellEffects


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


class RecordingTariffShell:
    def __init__(self):
        self.active_tab = "dashboard"
        self.details_period = None
        self.details_origin = "dashboard"
        self.calls = []
        self.tariffs = self

    def refresh_accounts(self):
        self.calls.append("accounts")

    def refresh_dashboard(self):
        self.calls.append("dashboard")

    def refresh_history(self):
        self.calls.append("history")

    def refresh_tariffs(self):
        self.calls.append("overview")

    def refresh_editor(self, account_key, effective_date):
        self.calls.append(("editor", account_key, effective_date))

    def show_details_view(self, period, origin="dashboard"):
        self.calls.append(("details", period, origin))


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
        self.parent = Gtk.Window()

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

    def test_main_window_declares_desktop_default_and_hard_minimum(self):
        """The GTK shell supports a 1024×700 desktop client, preferring 1200×800."""
        source = getsource(UtilityTrackerApp.do_activate)
        self.assertIn("set_default_size(1200, 800)", source)
        self.assertIn("set_size_request(1024, 700)", source)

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


class GtkTariffRefreshShellConformanceTests(unittest.TestCase):
    def test_tariff_success_refreshes_persisted_editor_but_general_tariff_refresh_stays_overview(self):
        shell = cast(Any, RecordingTariffShell())

        UtilityTrackerApp._apply_refreshes(
            shell, frozenset({RefreshTarget.TARIFFS}),
            TariffRefreshContext("water", "2026-06-15"),
        )
        self.assertEqual(
            ["overview", ("editor", "water", "2026-06-15")], shell.calls,
        )

        shell.calls.clear()
        UtilityTrackerApp._apply_refreshes(shell, frozenset({RefreshTarget.TARIFFS}))
        self.assertEqual(["overview"], shell.calls)

    def test_tariff_submission_without_context_refreshes_only_overview_without_error(self):
        shell = cast(Any, RecordingTariffShell())
        shell.workflows = type("Workflows", (), {
            "submit_tariffs": lambda _self, _command: MutationResult(
                "Тарифи збережено", frozenset({RefreshTarget.TARIFFS}),
            ),
        })()
        infos = []
        errors = []
        shell.show_info_dialog = lambda title, notice: infos.append((title, notice))
        shell.show_error_dialog = lambda title, message: errors.append((title, message))
        shell._apply_refreshes = lambda targets, tariff_refresh=None: (
            UtilityTrackerApp._apply_refreshes(shell, targets, tariff_refresh)
        )

        UtilityTrackerApp.submit_tariff_form(shell, object())

        self.assertEqual(["overview"], shell.calls)
        self.assertEqual([("Інформація", "Тарифи збережено")], infos)
        self.assertEqual([], errors)


if __name__ == "__main__":
    unittest.main()
