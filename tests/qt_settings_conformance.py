"""Settings, backups, Google Drive and recovery in real Qt windows."""
import os
from contextlib import contextmanager
from time import monotonic, sleep
from typing import Any
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from composition.qt_application import QtDesktop
from presentation.appearance import ThemeMode
from qt_ui.appearance import apply_theme, is_dark
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell
from qt_ui.views import QtPageForm
from tests.parity.settings_cases import SettingsCases
from tests.qt_dialog_helpers import WindowWatch, open_windows


class ShownDesktop:
    """The windows of a desktop whose main loop the test runs itself."""

    def __init__(self, desktop: QtDesktop):
        self.desktop = desktop
        self.backup_session = desktop.backup_session

    @property
    def settings(self) -> Any:
        assert isinstance(self.desktop.window, QtShell)
        return self.desktop.window.settings


class OpenedAddresses(QObject):
    def __init__(self):
        super().__init__()
        self.addresses: list[str] = []

    @Slot(QUrl)
    def open(self, address: QUrl) -> None:
        self.addresses.append(address.toString())


class QtSettingsTests(SettingsCases, TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_qt_application(["qt-settings"])

    def setUp(self):
        super().setUp()
        self.windows = WindowWatch(self)
        self.enterContext(patch.object(QtPageForm, "open_address", return_value=True))
        self.addCleanup(apply_theme, ThemeMode.AUTO)

    def show(self, launch):
        desktop = QtDesktop(launch, icon=QIcon)
        desktop._present()

        def close():
            desktop._stop_following_backups()
            desktop.backup_session.close()
            assert desktop.window is not None
            desktop.window.close()
            self.app.processEvents()

        self.addCleanup(close)
        self.app.processEvents()
        return ShownDesktop(desktop)

    def switch_to_settings(self, desktop):
        desktop.desktop.window.switch_tab("settings")

    def wait(self, condition):
        deadline = monotonic() + 10
        while not condition():
            self.assertLess(monotonic(), deadline, "Timed out")
            self.app.processEvents()
            sleep(0.002)
        self.app.processEvents()

    @contextmanager
    def chosen_file(self, path):
        with patch("qt_ui.views.choose_file", return_value=path):
            yield

    def confirmation(self, title):
        return next((window for window in open_windows() if window.windowTitle() == title), None)

    def window(self, desktop):
        return desktop.desktop.window

    def window_text(self, desktop):
        return self.rendered(self.window(desktop))

    def sidebar_text(self, desktop):
        return "\n".join(button.text() for button in self.window(desktop).findChildren(QPushButton))

    def theme_is_dark(self):
        return is_dark()

    def rendered(self, widget: QWidget):
        labels = [widget] if isinstance(widget, QLabel) else widget.findChildren(QLabel)
        return "\n".join(label.text() for label in labels if not label.isHidden())

    def find_button(self, widget, caption):
        return next(button for button in widget.findChildren(QPushButton)
                    if button.text() == caption and button.isVisible())

    def click(self, control):
        self.assertTrue(control.isEnabled())
        control.click()
        self.app.processEvents()

    def toggle(self, check):
        self.click(check)

    def fill(self, entry, value):
        entry.setText(value)

    def choose(self, control, key):
        control.setCurrentIndex(control.index_of(key))
        self.app.processEvents()

    def focused(self, control):
        return control.window().focusWidget() is control

    def control_enabled(self, control):
        return control.isEnabled()

    def test_restart_is_recorded_before_the_loop_ends(self):
        self.switch_to_a_restored_database()
        desktop, _, view = self.open_settings()
        with patch.object(self.app, "quit") as leave:
            self.click(view.controls["switch", self.database])
            self.answer("Перемкнути базу даних", "Підтвердити й перезапустити")
            leave.side_effect = lambda: self.assertEqual(1, len(self.restarts))
            self.wait(lambda: leave.called)
        self.assertTrue(desktop.backup_session.shutting_down)

    def test_link_in_a_text_opens_its_whole_address_and_keeps_the_line_height(self):
        address = "https://myaccount.google.com/connections"
        opened = OpenedAddresses()
        QDesktopServices.setUrlHandler("https", opened, "open")  # pyright: ignore[reportArgumentType]
        self.addCleanup(QDesktopServices.unsetUrlHandler, "https")
        form = QtPageForm()
        self.addCleanup(form.widget.close)
        form.start("Налаштування")
        area = form.add_section("Google Диск")
        area.add_text("", link=address).set_text(f"Відкличте дозвіл на сторінці {address}")
        area.add_text("Відкличте дозвіл")
        form.widget.resize(1000, 400)
        self.windows.expected.append(form.widget)
        form.widget.show()
        self.app.processEvents()
        link, plain = form.widget.findChildren(QLabel)[-2:]
        self.assertEqual(plain.height(), link.height())
        link.setFocus()
        QTest.keyClick(link, Qt.Key.Key_Tab)
        QTest.keyClick(link, Qt.Key.Key_Return)
        self.assertEqual([address], opened.addresses)
