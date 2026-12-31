"""Settings, backups, Google Drive and recovery in real Qt windows."""
import os
from contextlib import contextmanager
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from application.updates import InstallStage, UpdateFailure, Version
from composition.qt_application import QtDesktop
from presentation.appearance import ThemeMode
from qt_ui.appearance import apply_theme, is_dark
from qt_ui.bootstrap import create_qt_application
from qt_ui.shell import QtShell
from qt_ui.views import QtPageForm
from tests.parity.settings_cases import SettingsCases
from tests.qt_dialog_helpers import WindowWatch, open_windows
from tests.update_fake import MemoryInstaller, MemoryUpdates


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
        self.applied = []
        self.enterContext(patch.object(QtPageForm, "open_address", return_value=True))
        self.addCleanup(apply_theme, ThemeMode.AUTO)

    def show(self, launch):
        desktop = QtDesktop(launch, icon=QIcon, install=self.applied.append)
        desktop._present()

        def close():
            desktop._stop_following_sessions()
            desktop.update_session.close()
            desktop.backup_session.close()
            assert desktop.window is not None
            desktop.window.close()
            self.app.processEvents()

        self.addCleanup(close)
        self.app.processEvents()
        return ShownDesktop(desktop)

    def catalogue(self, desktop):
        return self.window(desktop).catalogue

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

    @contextmanager
    def browser(self, *, opens):
        with patch.object(QtPageForm, "open_address", return_value=opens) as opened:
            addresses: list[str] = []
            opened.side_effect = lambda url: addresses.append(url) or opens
            yield addresses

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

    def commands(self, widget):
        return {button.text() for button in widget.findChildren(QPushButton) if button.isVisible()}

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

    def test_strip_offers_a_new_version_until_it_is_hidden_and_again_at_the_next_start(self):
        updates = MemoryUpdates()
        updates.failure = UpdateFailure.NETWORK
        desktop, _, view = self.open_settings(updates=updates.services())
        shell = desktop.desktop.window
        session = desktop.desktop.update_session
        self.wait(lambda: not session._running)
        quiet = self.rendered(view.widget)
        self.assertFalse(shell.update_strip.isVisible())
        self.assertFalse(shell.log_banner.isVisible())
        self.assertNotIn("Не вдалося", quiet)

        field = view.entries["schedule-retention"]
        shell.activateWindow()
        field.setFocus()
        updates.failure, updates.latest_release = None, Version(1, 3, 0)
        updates.pass_time(hours=24)
        hourly, = (timer for timer in shell.findChildren(QTimer) if timer.interval() == 60 * 60 * 1000)
        hourly.timeout.emit()
        self.wait(shell.update_strip.isVisible)
        self.assertEqual("Доступна версія 1.3.0.", shell.update_strip_label.text())
        self.assertIs(field, shell.focusWidget())
        for opens in (True, False):
            with self.browser(opens=opens) as opened:
                QTest.mouseClick(self.find_button(shell.update_strip, "Завантажити"), Qt.MouseButton.LeftButton)
            self.assertEqual(["https://github.com/f0ska/utility-tracker/releases/latest"], opened)
            self.assertIs(field, shell.focusWidget())
            message = self.confirmation("Оновлення")
            self.assertEqual(opens, message is None)
            if message is not None:
                self.assertIn(opened[0], self.rendered(message))
                message.close()
        QTest.mouseClick(self.find_button(shell.update_strip, "Сховати"), Qt.MouseButton.LeftButton)
        self.assertIs(field, shell.focusWidget())
        updates.latest_release = Version(1, 4, 0)
        updates.pass_time(hours=24)
        hourly.timeout.emit()
        self.wait(lambda: "1.4.0" in self.rendered(view.widget))
        self.assertFalse(shell.update_strip.isVisible())

        requests = len(updates.requests)
        restarted, _, _ = self.open_settings(updates=updates.services())
        self.assertTrue(restarted.desktop.window.update_strip.isVisible())
        self.assertEqual(requests, len(updates.requests))

    def prepared(self):
        """Open the settings of a program that has a prepared version."""
        updates, installer = MemoryUpdates(Version(1, 3, 0)), MemoryInstaller()
        installer.answer.set()
        desktop, _, view = self.open_settings(updates=updates.services(installer=installer))
        shell = desktop.desktop.window
        self.wait(shell.update_strip.isVisible)
        shell.activateWindow()
        QTest.mouseClick(self.find_button(shell.update_strip, "Встановити"), Qt.MouseButton.LeftButton)
        self.wait(lambda: "Перезапустити" in self.commands(shell.update_strip))
        # Only the Windows installer can put a lost program back.
        self.assertNotIn("Якщо після оновлення програма не відкриється", self.rendered(view.widget))
        return desktop, view, shell

    def press_everything(self, shell):
        """Try the commands of the window with the mouse and the keyboard."""
        for button in shell.findChildren(QPushButton):
            if button.isVisible():
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                QTest.keyClick(button, Qt.Key.Key_Space)
        for key in (Qt.Key.Key_Tab, Qt.Key.Key_Space, Qt.Key.Key_Tab, Qt.Key.Key_Return):
            QTest.keyClick(shell.windowHandle(), key)
        self.app.processEvents()

    def test_window_takes_no_input_while_the_database_is_copied(self):
        for place in ("strip", "settings"):
            with self.subTest(place=place):
                desktop, view, shell = self.prepared()
                started, finish = Event(), Event()
                field = view.entries["schedule-retention"]
                field.setText("7")
                self.toggle(view.checks["schedule-enabled"])
                schedule = self.stored.schedule(self.selection.context)
                field.setFocus()
                self.app.processEvents()

                def copy(*_arguments, **_options):
                    started.set()
                    finish.wait(10)
                    raise OSError("copy failed")

                button = self.find_button(shell.update_strip if place == "strip" else view.widget, "Перезапустити")
                if place == "settings":
                    button.setFocus()
                with patch("adapters.sqlite_backups.publish_snapshot", copy):
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.assertTrue(started.wait(10))
                    self.press_everything(shell)
                    self.assertEqual("settings", shell.active_tab)
                    self.assertTrue(shell.update_strip.isVisible())
                    self.assertIn("Створюється копія бази даних", shell.update_strip_label.text())
                    self.assertEqual([], open_windows())
                    self.assertEqual(schedule, self.stored.schedule(self.selection.context))
                    self.assertEqual("7", field.text())
                    finish.set()
                    self.wait(shell.centralWidget().isEnabled)
                self.assertEqual([], self.applied)
                self.assertIn("Не вдалося створити копію бази даних", shell.update_strip_label.text())
                # Only a command given in the settings leads the focus to its failure there.
                if place == "strip":
                    self.assertIs(field, shell.focusWidget())
                else:
                    self.assertIn("Не вдалося створити копію", self.rendered(shell.focusWidget()))
                self.click(self.find_button(view.widget, "Зберегти розклад"))
                self.idle(desktop)
                self.assertEqual((True, 7), self.stored.schedule(self.selection.context))
                self.stored.save_schedule(self.selection.context, *schedule)
                self.assertIn("Перезапустити", self.commands(shell.update_strip))

    def test_busy_backups_postpone_the_restart(self):
        desktop, _, shell = self.prepared()
        finish = Event()
        desktop.backup_session.submit(lambda: finish.wait(10), lambda _result: None, self.fail)
        self.click(self.find_button(shell.update_strip, "Перезапустити"))
        self.assertIn("Зачекайте на завершення операції", shell.update_strip_label.text())
        self.assertTrue(shell.centralWidget().isEnabled())
        self.assertIs(InstallStage.PREPARED, desktop.desktop.update_session.status.stage)
        finish.set()
        self.idle(desktop)

    def test_hidden_strip_stays_away_while_the_installation_goes_on(self):
        desktop, view, shell = self.prepared()
        self.click(self.find_button(shell.update_strip, "Сховати"))
        self.assertFalse(shell.update_strip.isVisible())
        with patch("adapters.sqlite_backups.publish_snapshot", side_effect=OSError("copy failed")):
            self.click(self.find_button(view.widget, "Перезапустити"))
            self.wait(lambda: "Не вдалося створити копію" in self.text(desktop.settings.updates.alert))
        self.assertFalse(shell.update_strip.isVisible())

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
