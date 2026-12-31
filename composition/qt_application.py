"""Qt application and window lifecycle."""
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import cast

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow

from application.backups import BackupEntry
from application.updates import UpdateInstaller
from composition import DesktopApplication
from composition.launch import WorkspaceLaunch
from presentation.appearance import AppearancePreference
from presentation.settings.screen import SettingsServices
from presentation.startup import Recovery, show_first_run_failure, show_recovery
from qt_ui.appearance import apply_theme
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell
from qt_ui.views import QtPageForm

_UPDATE_CHECK_SECONDS = 60 * 60


class _MainLoop(QObject):
    """Run calls of any thread on the main loop."""

    _posted = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._posted.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def post(self, callback: Callable[[], None]) -> None:
        self._posted.emit(callback)

    def _run(self, callback: Callable[[], None]) -> None:
        callback()


class _StartupWindow(QMainWindow):
    """The main window while the workspace cannot be shown."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("UtilityTracker")
        self.setMinimumSize(1024, 700)
        self.resize(1200, 800)
        self.form = QtPageForm()
        self.setCentralWidget(self.form.widget)


class QtDesktop:
    """Show one launch in Qt windows; run returns after the backup worker has stopped.

    A restart is recorded by the launch and starts only after its locks are released, so this
    class ends the main loop then. install receives an update to apply before that restart.
    """

    def __init__(
        self, launch: WorkspaceLaunch, *, icon: Callable[[], QIcon], install: Callable[[UpdateInstaller], object],
    ):
        self.launch = launch
        self._icon = icon
        self._install = install
        self._loop = _MainLoop()
        self.backup_session = launch.backup_session(self._loop.post)
        self.update_session = launch.update_session(
            self._loop.post, backups=self.backup_session, restart=self._restart_updated,
        )
        self._theme = AppearancePreference(launch.settings.theme(), launch.settings.save_theme)
        self.window: QMainWindow | None = None

    def run(self, argv: list[str], /) -> int:
        application = create_qt_application(argv[:1], self._theme.mode)
        application.setWindowIcon(self._icon())
        # Closing the last window first cancels running work, and the loop ends after it.
        application.setQuitOnLastWindowClosed(False)
        application.lastWindowClosed.connect(self._end)
        try:
            self._present()
            return application.exec()
        finally:
            application.lastWindowClosed.disconnect(self._end)
            self._stop_following_sessions()
            self.update_session.close()
            self.backup_session.close()
            if self.window is not None:
                self.window.hide()

    def _end(self) -> None:
        if not self.backup_session.shutting_down:
            application = cast(QApplication, QApplication.instance())
            self.backup_session.begin_shutdown(application.quit)

    def _present(self) -> None:
        self.launch.present(self, self.backup_session)

    def _restart(self, record: Callable[[], object]) -> None:
        record()
        self._end()

    def _restart_with(self, entry: BackupEntry) -> None:
        self._restart(partial(self.launch.restart_with, entry))

    def _restart_updated(self, installer: UpdateInstaller) -> None:
        self._install(installer)
        self._restart(self.launch.restart_same)

    # Windows

    def _show(self, window: QMainWindow) -> None:
        previous, self.window = self.window, window
        if previous is not None:
            window.setGeometry(previous.geometry())
        window.show()
        if previous is not None:
            # The new window is open already, so the application does not end here.
            previous.close()
            previous.deleteLater()

    def _stop_following_sessions(self) -> None:
        if isinstance(self.window, QtShell):
            self.window.stop_following_sessions()

    def show_workspace(self, desktop: DesktopApplication) -> None:
        shell = QtShell(
            desktop.workflows, catalogue_only=self.launch.catalogue_only,
            settings=SettingsServices(
                theme=self._theme, apply_theme=apply_theme, backups=self.backup_session,
                restart=self._restart_with, updates=self.update_session, menu=self.launch.menu,
                reporting=desktop.workflows,
            ),
        )
        self._show(shell)
        # The clock decides whether a check is due: a window may stay open for days.
        timer = QTimer(shell)
        timer.timeout.connect(self.update_session.check_when_due)
        timer.start(_UPDATE_CHECK_SECONDS * 1000)
        self.update_session.check_when_due()

    def _show_form(self) -> QtPageForm:
        self._stop_following_sessions()
        window = _StartupWindow()
        self._show(window)
        return window.form

    def show_first_run_failure(self, error: Exception) -> None:
        show_first_run_failure(self._show_form(), error, self._present)

    def show_recovery(self, recovery: Recovery) -> None:
        restart_current = recovery.restart_current
        if restart_current is not None:
            recovery = replace(recovery, restart_current=partial(self._restart, restart_current))
        form = self._show_form()
        show_recovery(
            form, recovery, backups=self.backup_session, restart=self._restart_with,
            close=form.widget.window().close,
        )
