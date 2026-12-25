from collections.abc import Sequence

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from paths import APP_ID
from presentation.appearance import ThemeMode
from qt_ui.appearance import QtAppearance


def create_qt_application(arguments: Sequence[str], theme: str = ThemeMode.AUTO) -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    if existing is not None:
        raise RuntimeError("A non-GUI Qt application already exists")

    QCoreApplication.setOrganizationName("f0ska")
    QCoreApplication.setApplicationName("UtilityTracker")
    QCoreApplication.setApplicationVersion("0.1.0")
    application = QApplication(list(arguments))
    application.setDesktopFileName(APP_ID)
    QtAppearance(application, ThemeMode(theme))
    return application
