# pyright: reportMissingImports=false

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from application.desktop_contract import ExportArtifact


class GtkShellEffects:
    """Own GTK clipboard and export-delivery effects behind a small interface."""

    def __init__(
        self,
        on_success: Callable[[str, str], None],
        on_error: Callable[[str, str], None],
    ):
        self._on_success = on_success
        self._on_error = on_error

    def copy(self, text: str) -> None:
        self._clipboard().set(text)

    def _clipboard(self):
        display = Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("GTK display is unavailable")
        return display.get_clipboard()

    def save_export(
        self,
        parent: Gtk.Window,
        artifact: ExportArtifact,
    ) -> None:
        try:
            dialog = self._new_file_dialog()
            dialog.set_title("Зберегти звіт Excel")

            filters = Gio.ListStore.new(Gtk.FileFilter)
            xlsx_filter = Gtk.FileFilter()
            xlsx_filter.set_name("Excel файли (*.xlsx)")
            xlsx_filter.add_suffix("xlsx")
            filters.append(xlsx_filter)
            dialog.set_filters(filters)
            dialog.set_initial_name(artifact.suggested_filename)
            dialog.save(
                parent,
                None,
                lambda chooser, result: self._finish_export(
                    chooser,
                    result,
                    artifact,
                ),
            )
        except Exception as error:
            self._on_error(
                "Помилка експорту",
                f"Не вдалося відкрити діалог збереження:\n{error}",
            )

    def _new_file_dialog(self):
        return Gtk.FileDialog()

    def _finish_export(self, dialog, result, artifact: ExportArtifact) -> None:
        try:
            selected = dialog.save_finish(result)
        except GLib.Error as error:
            if self._is_cancelled(error):
                return
            self._on_error(
                "Помилка експорту",
                f"Не вдалося відкрити діалог збереження:\n{error.message}",
            )
            return

        path = selected.get_path() if selected else None
        if not path:
            self._on_error(
                "Помилка експорту",
                "Підтримується збереження лише в локальний файл.",
            )
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"

        try:
            self._save_atomically(artifact, path)
        except Exception as error:
            self._on_error(
                "Помилка експорту",
                f"Не вдалося виконати експорт:\n{error}",
            )
            return
        self._on_success(
            "Успішно",
            f"Звіт успішно експортовано в файл:\n{path}",
        )

    @staticmethod
    def _save_atomically(artifact: ExportArtifact, destination: str) -> None:
        target = Path(destination)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.stem}-",
            suffix=".xlsx",
            dir=target.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            artifact.workbook.save(temporary)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _is_cancelled(error: GLib.Error) -> bool:
        return any(
            error.matches(Gtk.dialog_error_quark(), code)
            for code in (
                Gtk.DialogError.CANCELLED,
                Gtk.DialogError.DISMISSED,
            )
        )
