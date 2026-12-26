"""Scenarios of settings, backups, Google Drive and recovery, run through the controls of each desktop.

A harness supplies show(launch), which returns the desktop with its settings and backup_session,
chosen_file(path), confirmation(title), window_text(desktop), theme_is_dark(), wait(condition) and
the controls named in household_screen_cases.
"""
from dataclasses import replace
from datetime import datetime
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from adapters.settings import SettingsStore
from adapters.sqlite_backups import SQLiteBackups
from application.backups import BackupError
from application.desktop.household_workflow import kyiv_clock
from application.drive_copies import (
    DriveConnection,
    DriveFailure,
    DriveWorkflow,
)
from composition import build_desktop_application
from composition.launch import WorkspaceLaunch
from tests.memory_drive import MemoryDrive

NOW: datetime = kyiv_clock().replace(year=2026, month=6, day=20, hour=9, minute=30)
RESTART = 'Підтвердити й перезапустити'


class SettingsCases:
    def setUp(self: Any):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(environ, {
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_STATE_HOME': str(self.root / 'state'),
            'XDG_DATA_HOME': str(self.root / 'data'),
        }))
        self.database = self.root / 'Робоча база.sqlite3'
        SQLiteCatalogueInitialConfiguration(self.database).complete()
        self.stored = SettingsStore()
        self.registry = SQLiteBackups(settings=self.stored, clock=lambda: NOW)
        self.selection = self.registry.select(None, lambda: self.database)
        self.backups = self.registry.bind(self.selection)
        self.restarts = []

    def switch_to_a_restored_database(self: Any):
        candidate = self.backups.prepare_restore(self.database)
        self.selection = self.registry.commit_switch(self.selection, candidate)
        self.backups = self.registry.bind(self.selection)
        return candidate

    def open_settings(self: Any, drive=None):
        desktop = self.show(WorkspaceLaunch(
            desktop=build_desktop_application(database=self.selection.path), settings=self.stored,
            commit=lambda: self.backups, restart_with=self.restarts.append,
            drive_workflow=None if drive is None else DriveWorkflow(drive, lambda: NOW),
        ))
        self.switch_to_settings(desktop)
        self.idle(desktop)
        return desktop, desktop.settings.backups, desktop.settings.view

    def idle(self: Any, desktop):
        session = desktop.backup_session
        # A finished operation can start another one, such as reading the changed list.
        for _ in range(3):
            self.wait(lambda: not session.busy and (
                session.drive is None or session.drive.status.activity is None
            ))

    def answer(self: Any, title, caption):
        window = self.confirmation(title)
        text = self.rendered(window)
        self.click(self.find_button(window, caption))
        self.assertIsNone(self.confirmation(title))
        return text

    def text(self: Any, part):
        return self.rendered(getattr(part, 'native', None) or part.widget)

    def test_copy_restore_and_deletion_of_databases(self: Any):
        previous = self.database
        self.switch_to_a_restored_database()
        desktop, backups, view = self.open_settings()
        copy = self.root / 'copy.sqlite3'
        with self.chosen_file(None):
            self.click(self.find_button(view.widget, 'Створити копію…'))
        self.assertEqual('', self.text(backups.alert))
        for expected in ('', f'Файл або супутній файл уже існує: {copy}'):
            with self.chosen_file(copy):
                self.click(self.find_button(view.widget, 'Створити копію…'))
            self.idle(desktop)
            self.assertEqual(expected, self.text(backups.alert))
        self.assertTrue(copy.is_file())

        with self.chosen_file(copy):
            self.click(self.find_button(view.widget, 'Відновити з файлу…'))
        text = self.answer('Відновити з резервної копії', 'Скасувати')
        self.assertIn(str(copy), text)
        self.assertIn('Незбережені зміни буде втрачено.', text)
        self.assertEqual([], self.restarts)

        self.click(view.controls['switch', previous])
        self.assertIn(str(previous), self.answer('Перемкнути базу даних', 'Скасувати'))

        self.click(view.controls['delete', previous])
        text = self.answer('Видалити попередню базу', 'Скасувати')
        self.assertIn('Файл буде видалено.', text)
        self.assertNotIn('Qt', text)
        self.assertTrue(previous.is_file())
        self.click(view.controls['delete', previous])
        self.answer('Видалити попередню базу', 'Видалити файл')
        self.idle(desktop)
        self.assertFalse(previous.exists())
        self.assertIn('Записів поки немає.', self.text(backups.previous))

        self.assertEqual([], self.restarts)
        with self.chosen_file(copy):
            self.click(self.find_button(view.widget, 'Відновити з файлу…'))
        self.answer('Відновити з резервної копії', RESTART)
        self.idle(desktop)
        restored, = self.restarts
        self.assertNotIn(restored.path, (copy, self.selection.path))
        self.assertTrue(restored.path.is_file())

    def test_schedule_is_checked_and_controls_wait_for_the_running_operation(self: Any):
        from threading import Event

        desktop, backups, view = self.open_settings()
        save = self.find_button(view.widget, 'Зберегти розклад')
        self.toggle(view.checks['schedule-enabled'])
        self.fill(view.entries['schedule-retention'], '0')
        self.click(save)
        self.assertEqual('Вкажіть додатну цілу кількість копій.', self.text(backups.alert))
        self.wait(lambda: self.focused(view.entries['schedule-retention']))
        self.assertFalse(self.backups.view().enabled)
        self.fill(view.entries['schedule-retention'], '2')
        self.click(save)
        self.idle(desktop)
        stored = self.backups.view()
        self.assertEqual((True, 2, ''), (stored.enabled, stored.retention, self.text(backups.alert)))
        release = Event()
        self.addCleanup(release.set)
        desktop.backup_session.submit(lambda: release.wait(10), lambda _result: None, self.fail)
        self.assertFalse(self.control_enabled(save))
        self.assertIn('Виконується резервне копіювання…', self.rendered(view.widget))
        release.set()
        self.idle(desktop)
        self.assertTrue(self.control_enabled(save))

    def test_theme_applies_at_once_and_returns_after_a_failed_save(self: Any):
        self.stored.save_theme('light')
        _, _, view = self.open_settings()
        self.assertFalse(self.theme_is_dark())
        self.choose(view.choices['theme'], 'dark')
        self.assertTrue(self.theme_is_dark())
        self.assertEqual('dark', SettingsStore().theme())
        with patch('adapters.settings.replace', side_effect=PermissionError):
            self.choose(view.choices['theme'], 'light')
        self.assertIn('Не вдалося зберегти тему. Спробуйте ще раз.', self.rendered(view.widget))
        self.assertEqual('dark', view.key('theme'))
        self.assertTrue(self.theme_is_dark())

    def test_drive_connects_copies_restores_and_disconnects(self: Any):
        drive = MemoryDrive(connected=False)
        drive.add('another', NOW.replace(month=2), self.backups.copy_current().content)
        desktop, backups, view = self.open_settings(drive)

        def press(caption):
            self.click(self.find_button(view.widget, caption))
            self.idle(desktop)

        drive.failures['consent'] = DriveFailure.ACCESS_DENIED
        press('Підключити Google Диск')
        self.assertNotEqual('', self.text(backups.drive.alert))
        self.assertIs(DriveConnection.NOT_CONNECTED, drive.state.connection)
        press('Підключити Google Диск')
        self.assertEqual('', self.text(backups.drive.alert))
        self.assertIn('Інша інсталяція', self.text(backups.monthly))
        press('Скопіювати зараз')
        self.assertEqual({'here', 'another'}, {copy.workspace for copy, _ in drive.copies.values()})

        self.click(self.find_button(view.widget, 'Відключити'))
        self.answer('Відключити Google Диск', 'Відключити')
        self.idle(desktop)
        self.assertEqual((DriveConnection.NOT_CONNECTED, 2), (drive.state.connection, len(drive.copies)))

        press('Підключити Google Диск')
        self.click(view.controls['restore', 1])
        self.idle(desktop)
        self.answer('Відновити з резервної копії', RESTART)
        self.idle(desktop)
        self.assertEqual(1, len(self.restarts))
        self.assertNotEqual(self.database, self.restarts[0].path)

    def test_recovery_offers_previous_databases_and_the_current_one(self: Any):
        candidate = self.switch_to_a_restored_database()
        candidate.path.unlink()
        issue = 'Збережена база даних відсутня'
        backups = self.registry.bind(replace(self.selection, reason=issue))
        attempts = []

        def restart_current():
            attempts.append('current')
            raise BackupError('Перезапуск недоступний')

        desktop = self.show(WorkspaceLaunch(
            database=candidate.path, settings=self.stored, issue=issue,
            recover=lambda _error: (backups, backups.view().previous),
            restart_with=self.restarts.append, restart_current=restart_current,
        ))
        text = self.window_text(desktop)
        self.assertIn('Не вдалося відкрити базу даних', text)
        self.assertIn(issue, text)
        self.click(self.find_button(self.window(desktop), 'Перезапустити з поточною базою'))
        self.assertEqual(['current'], attempts)
        self.assertIn('Перезапуск недоступний', self.window_text(desktop))
        self.click(self.find_button(self.window(desktop), RESTART))
        self.idle(desktop)
        self.assertEqual([self.database], [entry.path for entry in self.restarts])
        self.assertFalse(candidate.path.exists())

    def test_first_run_can_be_repeated_after_a_failure(self: Any):
        place = self.root / 'place'
        place.touch()
        database = place / 'new.sqlite3'
        desktop = self.show(WorkspaceLaunch(database=database, settings=self.stored))
        self.assertIn('Початкове налаштування', self.window_text(desktop))
        place.unlink()
        place.mkdir()
        self.click(self.find_button(self.window(desktop), 'Спробувати ще раз'))
        self.assertTrue(database.is_file())
        self.assertIn('Послуги й тарифи', self.sidebar_text(desktop))
