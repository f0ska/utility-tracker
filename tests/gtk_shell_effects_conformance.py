# pyright: reportMissingImports=false

import tempfile
import unittest
from decimal import Decimal
from inspect import getsource
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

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
        self.active_editor = None

    def complete_editor(self, editor):
        assert editor is None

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


class GtkTariffRefreshShellConformanceTests(unittest.TestCase):
    def test_tariff_refresh_preserves_exact_account_date_and_refresh_order(self):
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


class GtkTariffModalOutcomeTests(unittest.TestCase):
    """Real shell methods, actual modal routes and an isolated SQLite workflow."""

    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        from unittest.mock import patch

        from application.composition import DesktopApplication
        from tests.test_desktop_workflow import DesktopWorkflowPeriodTests

        self.fixture = DesktopWorkflowPeriodTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.workflow = self.fixture.workflow
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            self.app = cast(Any, UtilityTrackerApp(desktop=DesktopApplication(self.workflow)))
        self.app.win = Gtk.Window()
        self.app.build_ui()
        self.app.win.present()
        self.app.refresh_tariffs()
        self.addCleanup(self.app.win.destroy)
        self.infos = []
        self.app.show_info_dialog = lambda *args: self.infos.append(args)
        self.drain()

    @staticmethod
    def drain():
        import time
        for _ in range(8):
            while GLib.MainContext.default().iteration(False):
                pass
            time.sleep(.005)

    @staticmethod
    def button(window, label):
        from tests.gtk_tariffs_conformance import buttons
        return buttons(window, label)[0]

    def open_rate(self):
        self.button(self.app.tariffs.widget, 'Змінити').emit('clicked')
        self.drain()
        editor = self.app.tariffs.active_editor
        self.assertIsNotNone(editor)
        return editor

    def save(self, editor):
        caption = 'Зберегти тарифи' if editor.effective_date is not None else 'Зберегти обсяг'
        self.button(editor.window, caption).emit('clicked')
        self.drain()

    def child_window(self, parent):
        self.drain()
        return next(window for window in cast(Any, Gtk.Window).list_toplevels()
                    if window.get_visible() and window.get_transient_for() is parent)

    def database_state(self):
        with self.fixture.connections() as connection:
            return tuple(connection.iterdump())

    def retained(self, editor):
        return (editor.form, editor.account_key,
                {key: entry.get_text() for key, entry in editor.entries.items()},
                editor.effective_date.get_text() if editor.effective_date is not None else None)

    def test_rate_noop_immediate_success_and_quantity_success_close_without_reopening(self):
        from unittest.mock import patch

        for changed in (False, True):
            editor = self.open_rate()
            if changed:
                field = next(field for field in editor.form.fields if field.editable and field.initial is not None)
                editor.entries[field.key].set_text(str(field.initial + 1))
            with patch.object(self.workflow, 'submit_tariffs', wraps=self.workflow.submit_tariffs) as submit:
                self.save(editor)
                self.assertEqual(1, submit.call_count)
            self.assertFalse(editor.live)
            self.assertIsNone(self.app.tariffs.active_editor)
            self.assertTrue(self.button(self.app.tariffs.widget, 'Змінити'))
        self.button(self.app.tariffs.widget, 'Змінити обсяг').emit('clicked')
        editor = self.app.tariffs.active_editor
        self.assertIsNone(editor.effective_date)
        with patch.object(self.workflow, 'submit_quantity_defaults', wraps=self.workflow.submit_quantity_defaults) as submit:
            self.save(editor)
            self.assertEqual(1, submit.call_count)
        self.assertIsNone(self.app.tariffs.active_editor)

    def test_validation_and_reload_errors_preserve_context_raw_fields_and_focus(self):
        editor = self.open_rate()
        field = next(field for field in editor.form.fields if field.editable)
        editor.entries[field.key].set_text('  invalid  ')
        retained = self.retained(editor)
        self.save(editor)
        error = self.child_window(editor.window)
        self.assertEqual(retained, self.retained(editor))
        self.button(error, 'OK').emit('clicked')
        self.drain()
        focus = editor.window.get_focus()
        self.assertTrue(focus is editor.entries[field.key] or focus.is_ancestor(editor.entries[field.key]))
        editor.effective_date.set_text('bad-date')
        retained = self.retained(editor)
        editor.effective_date.emit('activate')
        error = self.child_window(editor.window)
        self.assertEqual(retained, self.retained(editor))
        self.button(error, 'OK').emit('clicked')
        self.drain()
        focus = editor.window.get_focus()
        self.assertTrue(focus is editor.effective_date or focus.is_ancestor(editor.effective_date))

    def prepare_prompt(self):
        if not getattr(self, "saved_period", False):
            self.fixture._save_complete_period()
            self.saved_period = True
        self.app.tariffs.refresh()
        editor = self.open_rate()
        field = next(field for field in editor.form.fields if field.key == 'tariff.rate.electricity.day')
        editor.entries[field.key].set_text('  ' + str(field.initial + 1) + '  ')
        self.save(editor)
        prompt = self.child_window(editor.window)
        self.assertTrue(prompt.get_modal())
        return editor, prompt

    def test_confirmation_yes_and_save_only_complete_origin_once(self):
        from unittest.mock import patch

        for recalculate in (True, False):
            with self.subTest(recalculate=recalculate):
                editor, prompt = self.prepare_prompt()
                with patch.object(self.workflow, 'resolve_tariff_recalculation', wraps=self.workflow.resolve_tariff_recalculation) as resolve, patch.object(self.workflow, 'cancel_confirmation', wraps=self.workflow.cancel_confirmation) as cancel:
                    # Captions come from the actual request rendered by the shell.
                    from tests.gtk_tariffs_conformance import descendants
                    choices = [node for node in descendants(prompt) if isinstance(node, Gtk.Button)]
                    choices[0 if recalculate else 1].emit('clicked')
                    self.drain()
                    self.assertEqual(1, resolve.call_count)
                    self.assertIs(recalculate, resolve.call_args.args[1])
                    self.assertEqual(0, cancel.call_count)
                self.assertIsNone(self.app.tariffs.active_editor)
                self.assertFalse(editor.live)

    def test_prompt_cancel_escape_close_destroy_and_parent_destroy_cancel_once(self):
        from unittest.mock import patch

        from gi.repository import Gdk

        for action in ('cancel', 'escape', 'close', 'destroy', 'editor', 'parent'):
            with self.subTest(action=action):
                editor, prompt = self.prepare_prompt()
                retained = self.retained(editor)
                database = self.database_state()
                with patch.object(self.workflow, 'resolve_tariff_recalculation', wraps=self.workflow.resolve_tariff_recalculation) as resolve, patch.object(self.workflow, 'cancel_confirmation', wraps=self.workflow.cancel_confirmation) as cancel:
                    if action == 'cancel':
                        self.button(prompt, 'Скасувати').emit('clicked')
                    elif action == 'escape':
                        prompt._on_key_pressed(None, Gdk.KEY_Escape, 0, 0)
                    elif action == 'close':
                        prompt.close()
                    elif action == 'destroy':
                        prompt.destroy()
                    elif action == 'editor':
                        editor.window.destroy()
                    else:
                        self.app.win.destroy()
                    self.drain()
                    self.assertEqual(1, cancel.call_count)
                    self.assertEqual(0, resolve.call_count)
                    self.assertEqual(database, self.database_state())
                    prompt.destroy()
                    self.assertEqual(1, cancel.call_count)
                if action not in ('editor', 'parent'):
                    self.assertIs(editor, self.app.tariffs.active_editor)
                    self.assertEqual(retained, self.retained(editor))
                    # A later Save creates a fresh token, then Cancel consumes it.
                    with patch.object(self.workflow, 'cancel_confirmation', wraps=self.workflow.cancel_confirmation) as cancel_again:
                        self.save(editor)
                        self.button(self.child_window(editor.window), 'Скасувати').emit('clicked')
                        self.assertEqual(1, cancel_again.call_count)
                        self.assertNotEqual(cancel.call_args.args[0], cancel_again.call_args.args[0])
                    editor.window.destroy()
                else:
                    self.assertIsNone(self.app.tariffs.active_editor)
                if action == 'parent':
                    break

    def test_resolution_conflict_consumes_token_retains_editor_and_identity_guard(self):
        from unittest.mock import patch

        from application.desktop_contract import ConflictError

        editor, prompt = self.prepare_prompt()
        retained = self.retained(editor)
        # A competing persisted rate makes the captured request stale.
        fresh = self.workflow.tariff_form(editor.form.effective_date, editor.account_key)
        field = next(field for field in fresh.fields if field.key == 'tariff.rate.electricity.day')
        assert field.initial is not None
        competing = self.workflow.submit_tariffs(fresh.submission({field.key: str(field.initial + 2)}))
        from application.desktop_contract import RecalculationRequest
        assert isinstance(competing, RecalculationRequest)
        self.workflow.resolve_tariff_recalculation(competing.token, False)
        with patch.object(self.workflow, 'resolve_tariff_recalculation', wraps=self.workflow.resolve_tariff_recalculation) as resolve, patch.object(self.workflow, 'cancel_confirmation', wraps=self.workflow.cancel_confirmation) as cancel:
            from tests.gtk_tariffs_conformance import descendants
            next(node for node in descendants(prompt) if isinstance(node, Gtk.Button)).emit('clicked')
            self.drain()
            self.assertEqual(1, resolve.call_count)
            self.assertEqual(0, cancel.call_count)
            with self.assertRaises(ConflictError):
                self.workflow.resolve_tariff_recalculation(resolve.call_args.args[0], False)
        self.assertEqual(retained, self.retained(editor))
        self.assertIs(editor, self.app.tariffs.active_editor)
        self.button(self.child_window(editor.window), 'OK').emit('clicked')
        editor.window.destroy()
        replacement = self.open_rate()
        self.app.tariffs.complete_editor(editor)
        self.assertIs(replacement, self.app.tariffs.active_editor)
        self.assertTrue(replacement.live)

    def test_retained_legacy_form_rejects_context_switch_without_rebinding(self):
        editor = self.open_rate()
        retained = self.retained(editor)
        context = self.workflow.context
        assert context is not None
        household = self.workflow.create_household(context, "Synthetic household")
        self.workflow.select_household(household.household_id)
        self.save(editor)
        error = self.child_window(editor.window)
        self.addCleanup(error.destroy)
        self.assertEqual(retained, self.retained(editor))
        self.assertIs(editor, self.app.tariffs.active_editor)
        self.assertTrue(error)
        self.assertEqual([], self.infos)

    def test_real_changed_date_activate_and_save_reload_before_submission(self):
        from unittest.mock import patch
        for activate in (True, False):
            editor = self.open_rate()
            original = editor.form
            key = next(iter(editor.entries))
            editor.entries[key].set_text('  123,45  ')
            editor.effective_date.set_text('2026-06-15')
            with patch.object(self.workflow, 'submit_tariffs', wraps=self.workflow.submit_tariffs) as submit:
                if activate:
                    editor.effective_date.emit('activate')
                else:
                    self.save(editor)
                self.assertEqual(0, submit.call_count)
                self.assertIs(editor, self.app.tariffs.active_editor)
                self.assertIsNot(original, editor.form)
                self.assertEqual('2026-06-15', editor.form.effective_date)
                self.assertNotEqual('  123,45  ', editor.entries[key].get_text())
                self.save(editor)
                self.assertEqual(1, submit.call_count)
                command = submit.call_args.args[0]
                self.assertEqual('2026-06-15', command.effective_date)
                self.assertEqual(editor.form.context, command.context)
                self.assertEqual(dict(editor.form.snapshots or {}), dict(command.snapshots))
                self.assertIsNone(self.app.tariffs.active_editor)

    def test_reader_failure_and_quantity_validation_retain_original_editor(self):
        from unittest.mock import patch

        from application.desktop_contract import ConflictError

        editor = self.open_rate()
        retained = self.retained(editor)
        database = self.database_state()
        with patch.object(self.workflow, 'tariff_form', side_effect=ConflictError('Synthetic reader conflict')):
            editor.effective_date.emit('activate')
        self.assertEqual(retained, self.retained(editor))
        self.assertEqual(database, self.database_state())
        self.button(self.child_window(editor.window), 'OK').emit('clicked')
        editor.window.destroy()
        self.button(self.app.tariffs.widget, 'Змінити обсяг').emit('clicked')
        editor = self.app.tariffs.active_editor
        key = next(iter(editor.entries))
        editor.entries[key].set_text('  invalid  ')
        retained = self.retained(editor)
        self.save(editor)
        self.assertEqual(retained, self.retained(editor))
        self.assertEqual(database, self.database_state())
        self.button(self.child_window(editor.window), 'OK').emit('clicked')
        self.drain()
        focus = editor.window.get_focus()
        self.assertTrue(focus is editor.entries[key] or focus.is_ancestor(editor.entries[key]))


if __name__ == "__main__":
    unittest.main()
