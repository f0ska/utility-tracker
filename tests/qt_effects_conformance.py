import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QWidget

from application.desktop.contract import ExportArtifact
from qt_ui.bootstrap import create_qt_application
from qt_ui.effects import QtShellEffects


class RecordingMessages:
    def __init__(self):
        self.infos: list[tuple[str, str]] = []
        self.errors: list[tuple[str, str]] = []

    def show_info(self, parent, title: str, message: str) -> None:
        del parent
        self.infos.append((title, message))

    def show_error(self, parent, title: str, message: str) -> None:
        del parent
        self.errors.append((title, message))


class RecordingChooser:
    def __init__(self, destination=None, error=None):
        self.destination = destination
        self.error = error
        self.calls = []

    def choose(self, parent, title, suggested_filename, file_filter):
        self.calls.append((parent, title, suggested_filename, file_filter))
        if self.error:
            raise self.error
        return self.destination


class RecordingWorkbook:
    def __init__(self, error=None):
        self.paths = []
        self.error = error

    def save(self, filename):
        self.paths.append(filename)
        if self.error:
            raise self.error
        Path(filename).write_text("workbook", encoding="utf-8")


class QtEffectsConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-effects-test"])

    def setUp(self):
        self.messages = RecordingMessages()
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.parent = QWidget()

    def tearDown(self):
        self.parent.deleteLater()
        self.temporary_directory.cleanup()
        self.application.processEvents()

    def effects(self, chooser):
        return QtShellEffects(self.messages, chooser)

    def test_copy_preserves_exact_text(self):
        self.effects(RecordingChooser()).copy(
            "10000000000001 4210 10450"
        )
        self.assertEqual(
            "10000000000001 4210 10450",
            self.application.clipboard().text(),
        )

    def test_export_normalizes_extension_and_saves_atomically(self):
        destination = self.directory / "report"
        chooser = RecordingChooser(str(destination))
        workbook = RecordingWorkbook()
        self.effects(chooser).save_export(
            self.parent,
            ExportArtifact(workbook, "Комуналка.xlsx"),
        )
        target = destination.with_suffix(".xlsx")
        self.assertEqual("workbook", target.read_text(encoding="utf-8"))
        self.assertEqual(1, len(workbook.paths))
        self.assertNotEqual(target, workbook.paths[0])
        self.assertEqual("Зберегти звіт Excel", chooser.calls[0][1])
        self.assertEqual("Комуналка.xlsx", chooser.calls[0][2])
        self.assertEqual(1, len(self.messages.infos))
        self.assertEqual([], self.messages.errors)

    def test_cancel_is_silent_but_chooser_failure_is_reported(self):
        self.effects(RecordingChooser()).save_export(
            self.parent,
            ExportArtifact(RecordingWorkbook(), "report.xlsx"),
        )
        self.assertEqual([], self.messages.infos)
        self.assertEqual([], self.messages.errors)

        self.effects(RecordingChooser(error=RuntimeError("portal unavailable"))).save_export(
            self.parent,
            ExportArtifact(RecordingWorkbook(), "report.xlsx"),
        )
        self.assertIn("portal unavailable", self.messages.errors[0][1])

    def test_workbook_failure_preserves_existing_destination(self):
        destination = self.directory / "report.xlsx"
        destination.write_text("original", encoding="utf-8")
        self.effects(RecordingChooser(str(destination))).save_export(
            self.parent,
            ExportArtifact(
                RecordingWorkbook(OSError("disk full")),
                "report.xlsx",
            ),
        )
        self.assertEqual(
            "original",
            destination.read_text(encoding="utf-8"),
        )
        self.assertIn("disk full", self.messages.errors[0][1])
        self.assertEqual([], list(self.directory.glob(".report-*.xlsx")))


if __name__ == "__main__":
    unittest.main()
