from collections.abc import Callable
from typing import Protocol

from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from application.desktop.contract import ExportArtifact
from export_delivery import (
    normalize_xlsx_path,
    save_export_atomically,
)


class SaveFileChooser(Protocol):
    def choose(
        self,
        parent: QWidget,
        title: str,
        suggested_filename: str,
        file_filter: str,
    ) -> str | None: ...


class QtSaveFileChooser:
    def choose(
        self,
        parent: QWidget,
        title: str,
        suggested_filename: str,
        file_filter: str,
    ) -> str | None:
        filename, _selected_filter = QFileDialog.getSaveFileName(
            parent,
            title,
            suggested_filename,
            file_filter,
        )
        return filename or None


class QtShellEffects:
    """Own Qt clipboard and export-delivery effects behind a small interface."""

    def __init__(
        self,
        on_success: Callable[[str, str], None],
        on_error: Callable[[str, str], None],
        chooser: SaveFileChooser | None = None,
    ):
        self._on_success = on_success
        self._on_error = on_error
        self._chooser = chooser or QtSaveFileChooser()

    def copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def save_export(
        self,
        parent: QWidget,
        artifact: ExportArtifact,
    ) -> None:
        try:
            destination = self._chooser.choose(
                parent,
                "Зберегти звіт Excel",
                artifact.suggested_filename,
                "Excel файли (*.xlsx)",
            )
        except Exception as error:
            self._on_error(
                "Помилка експорту",
                f"Не вдалося відкрити діалог збереження:\n{error}",
            )
            return
        if destination is None:
            return
        destination = normalize_xlsx_path(destination)

        try:
            save_export_atomically(artifact, destination)
        except Exception as error:
            self._on_error(
                "Помилка експорту",
                f"Не вдалося виконати експорт:\n{error}",
            )
            return
        self._on_success(
            "Успішно",
            f"Звіт успішно експортовано в файл:\n{destination}",
        )
