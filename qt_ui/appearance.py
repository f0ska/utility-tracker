"""Apply the saved theme and follow the system one while the application runs."""
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QApplication, QStyleFactory

from presentation.appearance import ThemeMode
from qt_ui.styles import application_stylesheet, native_palette

_DARK_PROPERTY = "utilitytracker-dark"
_SCHEMES = {
    ThemeMode.AUTO: Qt.ColorScheme.Unknown,
    ThemeMode.LIGHT: Qt.ColorScheme.Light,
    ThemeMode.DARK: Qt.ColorScheme.Dark,
}


def is_dark() -> bool:
    application = QApplication.instance()
    return application is not None and bool(application.property(_DARK_PROPERTY))


class QtAppearance(QObject):
    """Own the style and palette of one application."""

    def __init__(self, application: QApplication, mode: ThemeMode):
        super().__init__(application)
        self._application = application
        self._mode = mode
        self._applied: bool | None = None
        style = QStyleFactory.create("Fusion")
        if style is not None:
            application.setStyle(style)
        application.styleHints().colorSchemeChanged.connect(lambda _scheme: self._render())
        self.apply(mode)

    def apply(self, mode: ThemeMode) -> None:
        self._mode = mode
        # Native dialogs and window frames follow the same choice.
        self._application.styleHints().setColorScheme(_SCHEMES[mode])
        self._render()

    def _render(self) -> None:
        dark = self._mode is ThemeMode.DARK or (
            self._mode is ThemeMode.AUTO
            and self._application.styleHints().colorScheme() is Qt.ColorScheme.Dark
        )
        if dark is self._applied:
            return
        self._applied = dark
        self._application.setProperty(_DARK_PROPERTY, dark)
        self._application.setPalette(native_palette(dark))
        self._application.setStyleSheet(application_stylesheet(dark))


def apply_theme(mode: ThemeMode) -> None:
    """Show another theme in every window of the running application."""
    application = QApplication.instance()
    assert isinstance(application, QApplication)
    appearance = application.findChild(QtAppearance)
    if appearance is None:
        QtAppearance(application, mode)
    else:
        appearance.apply(mode)
