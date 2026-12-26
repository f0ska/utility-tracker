import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QLineEdit,
    QWidget,
)

from paths import APP_ID
from qt_ui.bootstrap import create_qt_application

ROOT = Path(__file__).resolve().parents[1]
# Stand-in for a launch: the runtime hook of a package has set both variables before it.
LAUNCH = '''
import json, subprocess, sys
from qt_ui.bootstrap import create_qt_application
sys.platform, sys.frozen = sys.argv[1], sys.argv[2] == "packaged"
sys._MEIPASS = sys.argv[3]
application = create_qt_application(["launch"])
sys.platform = "linux"
started = subprocess.run(
    [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
    capture_output=True, check=True,
)
print(json.dumps([application.libraryPaths(), json.loads(started.stdout), application.applicationVersion()]))
'''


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

    def test_texts_of_qt_are_ukrainian_and_keep_their_shortcuts(self):
        field = QLineEdit("текст")
        captions = [action.text().replace("&", "") for action in field.createStandardContextMenu().actions()]
        self.assertIn("Копіювати\tCtrl+C", captions)
        self.assertIn("Вставити\tCtrl+V", captions)
        cancel = QDialogButtonBox.StandardButton.Cancel
        buttons = QDialogButtonBox(cancel)
        self.assertEqual("Скасувати", buttons.button(cancel).text())

    def test_package_has_its_version_and_on_linux_keeps_its_qt_paths_from_other_programs(self):
        with tempfile.TemporaryDirectory() as directory:
            plugins = str(Path(directory).resolve())
            (Path(directory) / "VERSION").write_text("1.2.3\n")
            paths = {"QT_PLUGIN_PATH": plugins, "QML2_IMPORT_PATH": plugins}
            for platform, origin, expected in (
                ("linux", "packaged", {}), ("linux", "source", paths), ("win32", "packaged", paths),
            ):
                with self.subTest(platform=platform, origin=origin):
                    launched = subprocess.run(
                        [sys.executable, "-c", LAUNCH, platform, origin, directory], cwd=ROOT, env=os.environ | paths,
                        capture_output=True, text=True, check=True, timeout=60,
                    )
                    library_paths, environment, version = json.loads(launched.stdout)
                    self.assertIn(plugins, library_paths)
                    self.assertEqual("1.2.3" if origin == "packaged" else "", version)
                    self.assertEqual(expected, {name: environment[name] for name in paths if name in environment})
