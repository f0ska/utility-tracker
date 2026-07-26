import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from paths import APP_ID
from qt_app import main, preview_database_path
from qt_ui.bootstrap import create_qt_application


class QtBootstrapConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = create_qt_application(["qt-bootstrap-test"])

    def test_essentials_exposes_required_modules_and_application_metadata(self):
        self.assertIsInstance(self.application, QApplication)
        self.assertEqual("UtilityTracker", QCoreApplication.applicationName())
        self.assertEqual(APP_ID, self.application.desktopFileName())

        widget = QWidget()
        widget.show()
        QTest.qWait(1)
        self.assertTrue(widget.isVisible())
        widget.close()
        widget.deleteLater()
        self.application.processEvents()

    def test_preview_database_must_exist(self):
        with self.assertRaisesRegex(ValueError, "existing file"):
            preview_database_path("/definitely/missing/utilitytracker.sqlite3")

    def test_preview_database_rejects_production_path_and_same_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            production = Path(directory) / "production.sqlite3"
            alias = Path(directory) / "production-alias.sqlite3"
            production.touch()
            os.link(production, alias)

            for candidate in (production, alias):
                with self.subTest(candidate=candidate):
                    with self.assertRaisesRegex(ValueError, "production database"):
                        preview_database_path(str(candidate), production)

    def test_preview_database_accepts_an_isolated_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            production = Path(directory) / "production.sqlite3"
            preview = Path(directory) / "preview.sqlite3"
            production.touch()
            preview.touch()

            self.assertEqual(
                preview.resolve(),
                preview_database_path(str(preview), production),
            )

    def test_entrypoint_starts_and_stops_without_showing_business_screen(self):
        with tempfile.TemporaryDirectory() as directory:
            production = Path(directory) / "production.sqlite3"
            preview = Path(directory) / "preview.sqlite3"
            production.touch()
            preview.touch()

            original_production = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = directory
            try:
                self.assertEqual(0, main(["--database", str(preview)]))
            finally:
                if original_production is None:
                    os.environ.pop("XDG_DATA_HOME", None)
                else:
                    os.environ["XDG_DATA_HOME"] = original_production
