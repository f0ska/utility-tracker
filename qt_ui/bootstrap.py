import os
import sys
from collections.abc import Sequence

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator
from PySide6.QtWidgets import QApplication

from paths import APP_ID, is_packaged, package_version
from presentation.appearance import ThemeMode
from qt_packaging import QT_TRANSLATION
from qt_ui.appearance import QtAppearance
from qt_ui.focus_ring import FocusRing


def _release_bundle_paths() -> None:
    """Keep the Qt paths of the bundle from programs started from here.

    The runtime hook of PyInstaller sets them. Qt keeps the plugin paths it read while the
    application was created; the QML path has no reader here.
    """
    if sys.platform == "linux" and is_packaged():
        for name in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
            os.environ.pop(name, None)


def _use_ukrainian_qt_texts(application: QApplication) -> None:
    """Translate what Qt supplies, such as the menu of a field, in every system language.

    The locale stays, so numbers and dates keep their format. A Qt without the file stays English.
    """
    translator = QTranslator(application)
    if translator.load(QT_TRANSLATION, QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        application.installTranslator(translator)


def create_qt_application(arguments: Sequence[str], theme: str = ThemeMode.AUTO) -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    if existing is not None:
        raise RuntimeError("A non-GUI Qt application already exists")

    QCoreApplication.setOrganizationName("f0ska")
    QCoreApplication.setApplicationName("UtilityTracker")
    QCoreApplication.setApplicationVersion(package_version() or "")
    application = QApplication(list(arguments))
    _release_bundle_paths()
    application.setDesktopFileName(APP_ID)
    _use_ukrainian_qt_texts(application)
    QtAppearance(application, ThemeMode(theme))
    FocusRing(application)
    return application
