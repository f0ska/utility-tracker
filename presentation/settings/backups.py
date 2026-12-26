"""Database backups on the settings page: files, the monthly schedule and earlier databases."""
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Protocol

from application.backups import (
    BackupContent,
    BackupEntry,
    BackupError,
    BackupView,
    BackupWorkflow,
)
from application.drive_copies import CopyRow, DriveListing, copy_rows
from presentation.command_errors import storage_error_message
from presentation.drive_copies import copy_marks, copy_month
from presentation.views import Badges, Command, PageForm, Records, Table

from .drive import DriveService, DriveSettings

BACKUP_FILE_NAME = 'UtilityTracker-backup.sqlite3'
_ENABLED, _RETENTION = 'schedule-enabled', 'schedule-retention'
_BUSY = 'Виконується резервне копіювання…'
_RESTORE = 'Відновити з резервної копії'
_RESTART_NOTICE = 'Застосунок автоматично перезапуститься. Незбережені зміни буде втрачено.'


class BackupService(Protocol):
    """Backup operations of the application, which run one at a time for all its windows."""

    workflow: BackupWorkflow | None
    unavailable_reason: str | None
    startup_error: str | None
    busy: bool

    @property
    def drive(self) -> DriveService | None:
        """The Drive operations, or None where copies on Drive are not offered."""
        ...

    def attach(self, view: Any) -> None: ...

    def detach(self, view: Any) -> None: ...

    def post(self, callback: Callable[[], None]) -> None:
        """Run a call after the current one."""
        ...

    def submit[Result](
        self, operation: Callable[[], Result],
        completed: Callable[[Result], None], failed: Callable[[Exception], None],
        *, inventory_changed: bool = True, origin: Any = None,
    ) -> None: ...


class BackupSettings:
    """The sections of one window; the service tells it about the operations of the others."""

    def __init__(
        self, service: BackupService, view: PageForm, *,
        restart: Callable[[BackupEntry], object], is_shown: Callable[[], bool],
    ):
        self._service = service
        self._view = view
        self._restart = restart
        self._is_shown = is_shown
        self._running = False
        self._external_busy = service.busy
        self._ready = False
        self._dirty = False
        self._needs_refresh = True
        self._monthly_entries: tuple[BackupEntry, ...] = ()
        self._listing: DriveListing | None = None
        self._drive_restores: tuple[Command, ...] = ()

        self.commands = view.add_section('Резервне копіювання').add_commands()
        self.commands.add('Створити копію…', self._choose_destination, role='primary')
        self.commands.add('Відновити з файлу…', self._choose_source)
        self.status = view.add_status()
        self.alert = view.add_feedback()

        self.schedule = view.add_section(
            'Щомісячне копіювання',
            'Копія створюється у фоновому режимі під час першого запуску за місяць за київським часом.',
        )
        view.option(_ENABLED, 'Створювати щомісячні копії', area=self.schedule)
        view.entry(
            _RETENTION, 'Кількість копій, які потрібно зберігати', 3, area=self.schedule, digits=True,
        )
        for key in (_ENABLED, _RETENTION):
            view.watch(key, self._schedule_edited)
        self.schedule.add_commands().add('Зберегти розклад', self._save_schedule, role='primary')

        self.drive = DriveSettings(service, view)
        self.monthly = view.add_records('Щомісячні резервні копії')
        self.previous = view.add_records('Попередні бази даних')
        self._sync_controls()
        service.attach(self)

    # State

    def open(self) -> None:
        """Bring the shown page up to date."""
        self.drive.open()
        if self._external_busy:
            self._show_status(_BUSY)
            return
        if self._running:
            return
        if self._service.workflow is None:
            for area in (self.schedule, self.monthly, self.previous):
                area.set_visible(False)
            self._show_status(self._service.unavailable_reason or 'Резервне копіювання недоступне.')
            return
        self._refresh()

    def close(self) -> None:
        self.drive.close()
        self._service.detach(self)

    def backup_state_changed(self, busy: bool, *, inventory_changed: bool) -> None:
        self._needs_refresh |= inventory_changed
        was_busy = self._external_busy
        self._external_busy = busy
        if self._running:
            return
        self._sync_controls()
        if not self._is_shown():
            return
        if busy:
            self._show_status(_BUSY)
        elif self._needs_refresh:
            # Another window may be told about the same operation after this one.
            self._service.post(self._refresh_if_idle)
        elif was_busy:
            self._show_status('')

    def drive_state_changed(self) -> None:
        self.drive.sync()
        if self._ready and self._listed_copies() is not self._listing:
            self._show_copies()
        self._sync_drive_restores()

    def _refresh_if_idle(self) -> None:
        if self._needs_refresh and self._is_shown() and not (self._running or self._external_busy):
            self._refresh()

    def _sync_controls(self) -> None:
        enabled = self._ready and not (self._running or self._external_busy)
        for area in (self.commands, self.schedule, self.monthly, self.previous):
            area.set_enabled(enabled)
        self.drive.set_backup_busy(not enabled)

    def _show_status(self, message: str) -> None:
        self.status.set_text(message)
        self.status.set_visible(bool(message))

    def _show_error(self, message: str, *, focus: str | None = None) -> None:
        self._show_status('')
        if self._is_shown():
            self.alert.show(message, focus=focus)
        else:
            self.alert.set_text(message)

    def _failed(self, error: Exception) -> None:
        self._show_error(storage_error_message(error))

    def _workflow(self) -> BackupWorkflow:
        workflow = self._service.workflow
        # The commands are enabled only after the inventory was read through it.
        assert workflow is not None
        return workflow

    def _run[Result](
        self, operation: Callable[[], Result], completed: Callable[[Result], None], *,
        progress: str = 'Виконується операція…', inventory_changed: bool = True,
    ) -> None:
        if self._running or self._external_busy:
            self._show_error('Зачекайте на завершення операції з резервними копіями.')
            return
        self._running = True
        self._sync_controls()
        self.alert.set_text('')
        self._show_status(progress)

        def finish() -> None:
            self._running = False
            self._external_busy = False
            self._sync_controls()

        def succeeded(result: Result) -> None:
            finish()
            completed(result)

        def failed(error: Exception) -> None:
            finish()
            self._failed(error)

        self._service.submit(
            operation, succeeded, failed, inventory_changed=inventory_changed, origin=self,
        )

    # Inventories

    def _refresh(self) -> None:
        self._needs_refresh = False

        def loaded(view: BackupView) -> None:
            self._display_inventory(view)
            self._show_status('')
            if self._service.startup_error:
                self._show_error(f'Щомісячну копію не створено. {self._service.startup_error}')

        self._run(
            self._workflow().view, loaded, progress='Завантаження списків…', inventory_changed=False,
        )

    def _display_inventory(self, view: BackupView) -> None:
        if not self._dirty:
            self._view.set_checked(_ENABLED, view.enabled)
            self._view.set_text(_RETENTION, str(view.retention))
        self.drive.set_schedule(view.enabled)
        self._monthly_entries = view.monthly
        self._show_copies()
        self._show_previous(view.previous)
        self._ready = True
        self._sync_controls()

    def _listed_copies(self) -> DriveListing | None:
        drive = self._service.drive
        return drive.status.listing if drive is not None else None

    def _show_copies(self) -> None:
        """List local monthly copies together with the copies on Drive."""
        self._listing = self._listed_copies()
        copies = copy_rows(self._monthly_entries, self._listing)
        table = _show_records(self.monthly, ('Місяць', 'Дата', 'Розмір (Б)', 'Де зберігається', 'Дії'), [
            (copy_month(copy), f'{copy.date:%d.%m.%Y %H:%M}', str(copy.size), Badges(copy_marks(copy)))
            for copy in copies
        ])
        drive_restores = []
        for row, copy in enumerate(copies):
            assert table is not None
            restore = table.add_row_command(
                row, ('restore', row), 'Відновити…', lambda copy=copy: self._restore_copy(copy),
            )
            if copy.local is None:
                drive_restores.append(restore)
        self._drive_restores = tuple(drive_restores)
        self._sync_drive_restores()

    def _sync_drive_restores(self) -> None:
        """Drive copies need a free Drive; local copies in the same list do not."""
        drive = self._service.drive
        free = drive is not None and drive.status.activity is None
        for command in self._drive_restores:
            command.set_enabled(free)

    def _show_previous(self, entries: tuple[BackupEntry, ...]) -> None:
        table = _show_records(self.previous, ('Файл', 'Дата', 'Розмір (Б)', 'Дії'), [
            (str(entry.path), f'{entry.date:%d.%m.%Y %H:%M}', str(entry.size)) for entry in entries
        ])
        for row, entry in enumerate(entries):
            assert table is not None
            table.add_row_command(
                row, ('switch', entry.path), 'Перемкнути…', lambda entry=entry: self._switch(entry),
            )
            table.add_row_command(
                row, ('delete', entry.path), 'Видалити…', lambda entry=entry: self._delete(entry), role='danger',
            )

    # Schedule

    def _schedule_edited(self) -> None:
        self._dirty = True

    def _save_schedule(self) -> None:
        try:
            retention = int(self._view.text(_RETENTION))
            if retention < 1:
                raise ValueError
        except ValueError:
            self._show_error('Вкажіть додатну цілу кількість копій.', focus=_RETENTION)
            return
        enabled = self._view.checked(_ENABLED)
        workflow = self._workflow()

        def save() -> BackupView:
            workflow.configure(enabled, retention)
            return workflow.view()

        def saved(view: BackupView) -> None:
            self._dirty = False
            self._display_inventory(view)
            self._show_status('Розклад збережено.')

        self._run(save, saved)

    # Files and confirmations

    def _choose_destination(self) -> None:
        def create(path: Path) -> None:
            self._run(
                lambda: self._workflow().create_manual(path),
                lambda entry: self._show_status(f'Резервну копію збережено: {entry.path}'),
            )

        self._view.choose_file('Зберегти резервну копію', create, self._show_error, save_as=BACKUP_FILE_NAME)

    def _choose_source(self) -> None:
        self._view.choose_file(
            'Вибрати резервну копію', lambda path: self._restore(path, str(path)), self._show_error,
        )

    def _restore(self, source: Path | BackupEntry | BackupContent, subject: str) -> None:
        self._confirm_restart(_RESTORE, subject, lambda: self._workflow().prepare_restore(source))

    def _restore_copy(self, copy: CopyRow) -> None:
        if copy.local is not None:
            self._restore(copy.local, str(copy.local.path))
            return
        assert copy.remote is not None
        subject = f"Копія від {copy.date:%d.%m.%Y %H:%M}. {', '.join(copy_marks(copy))}."
        self.drive.download(copy.remote, lambda content: self._restore(content, subject))

    def _switch(self, entry: BackupEntry) -> None:
        self._confirm_restart(
            'Перемкнути базу даних', str(entry.path), lambda: self._workflow().prepare_switch(entry),
        )

    def _confirm_restart(self, title: str, subject: str, operation: Callable[[], BackupEntry]) -> None:
        def restart(entry: BackupEntry) -> None:
            try:
                self._restart(entry)
            except (BackupError, OSError) as error:
                self._failed(error)

        self._view.confirm(
            title, (subject, _RESTART_NOTICE), 'Підтвердити й перезапустити',
            lambda: self._run(operation, restart),
        )

    def _delete(self, entry: BackupEntry) -> None:
        def delete() -> BackupView:
            workflow = self._workflow()
            workflow.delete(entry)
            return workflow.view()

        def deleted(view: BackupView) -> None:
            self._display_inventory(view)
            self._show_status(f'Базу видалено: {entry.path}')

        self._view.confirm(
            'Видалити попередню базу', (str(entry.path), 'Файл буде видалено.'), 'Видалити файл',
            lambda: self._run(delete, deleted), destructive=True,
        )


def _show_records(
    records: Records, headers: tuple[str, ...], rows: Iterable[tuple[str | Badges, ...]],
) -> Table | None:
    rows = tuple(rows)
    if not rows:
        records.show_text('Записів поки немає.')
        return None
    return records.show_table(headers, rows, numeric_columns=(2,), expanding_columns=(0,))
