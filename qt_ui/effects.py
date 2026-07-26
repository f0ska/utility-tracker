from typing import Protocol

from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from application.desktop_contract import ExportArtifact
from application.export_delivery import (
    normalize_xlsx_path,
    save_export_atomically,
)


class EffectMessages(Protocol):
    def show_info(self, parent: QWidget, title: str, message: str) -> None: ...

    def show_error(self, parent: QWidget, title: str, message: str) -> None: ...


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
        messages: EffectMessages,
        chooser: SaveFileChooser | None = None,
    ):
        self._messages = messages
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
            self._messages.show_error(
                parent,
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
            self._messages.show_error(
                parent,
                "Помилка експорту",
                f"Не вдалося виконати експорт:\n{error}",
            )
            return
        self._messages.show_info(
            parent,
            "Успішно",
            f"Звіт успішно експортовано в файл:\n{destination}",
        )
