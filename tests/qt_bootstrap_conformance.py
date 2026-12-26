import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from paths import APP_ID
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
