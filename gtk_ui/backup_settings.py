"""Backup controls and file dialogs on the GTK Settings route."""
# ruff: noqa: E402
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from application.backups import BackupError
from application.drive_copies import copy_rows
from gtk_ui.dialogs import confirm_action
from gtk_ui.drive_settings import GtkDriveSettings
from gtk_ui.form_style import (
    action,
    actions,
    details_table,
    entry_row,
    feedback,
    present_feedback,
)
from gtk_ui.shell_effects import GtkShellEffects
from presentation.drive_copies import copy_marks, copy_month


class GtkBackupSettings:
    def __init__(self, shell, page):
        self.shell = shell
        self._page = page.widget
        self._running = False
        self._external_busy = False
        self._ready = False
        self._dirty = False
        self._needs_refresh = True
        self._native_chooser = None
        self._monthly_entries = ()
        self._listing = None
        self._drive_restores = ()

        section = page.add_section("Резервне копіювання")
        self.commands = actions()
        action(self.commands, "Створити копію…", lambda: self._choose_file(save=True), "btn-primary")
        action(self.commands, "Відновити з файлу…", lambda: self._choose_file(save=False))
        section.add(self.commands)

        self.status = Gtk.Label(xalign=0, wrap=True, margin_top=16)
        self.status.add_css_class("reminder-banner-info")
        self.status.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.status.set_visible(False)
        page.body.append(self.status)
        self.alert = feedback()
        self.alert.set_margin_top(16)
        page.body.append(self.alert)

        self.schedule = page.add_section(
            "Щомісячне копіювання",
            "Копія створюється у фоновому режимі під час першого запуску за місяць "
            "за київським часом.",
        )
        self.enabled = Gtk.CheckButton(label="Створювати щомісячні копії")
        self.schedule.add(self.enabled)
        self.retention = entry_row(self.schedule, "Кількість копій, які потрібно зберігати", 3)
        self.retention.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.enabled.connect("toggled", self._schedule_edited)
        self.retention.connect("changed", self._schedule_edited)
        footer = actions()
        action(footer, "Зберегти розклад", self._save_schedule, "btn-primary")
        self.schedule.add(footer)

        self.drive = GtkDriveSettings(shell, page)
        self.monthly = self._inventory(page, "Щомісячні резервні копії")
        self.previous = self._inventory(page, "Попередні бази даних")
        page.widget.connect("map", self._mapped)
        self._sync_controls()

    @staticmethod
    def _inventory(page, title):
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=24)
        label = Gtk.Label(label=title, xalign=0, wrap=True)
        label.add_css_class("settings-section-title")
        section.append(label)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        section.append(content)
        page.body.append(section)
        return content

    def _mapped(self, _widget):
        self.drive.opened()
        if self._external_busy:
            self._status("Виконується резервне копіювання…")
            return
        if self._running:
            return
        if self.shell.backup_workflow is None:
            for widget in (self.schedule, self.monthly.get_parent(), self.previous.get_parent()):
                widget.set_visible(False)
            self._status(self.shell.backup_unavailable_reason or "Резервне копіювання недоступне.")
            return
        self._refresh()

    def backup_state_changed(self, busy, *, inventory_changed=False):
        self._needs_refresh |= inventory_changed
        was_busy = self._external_busy
        self._external_busy = busy
        if self._running:
            return
        self._sync_controls()
        if not self._page.get_mapped():
            return
        if busy:
            self._status("Виконується резервне копіювання…")
        elif self._needs_refresh:
            GLib.idle_add(self._refresh_if_idle)
        elif was_busy:
            self._status("")

    def drive_state_changed(self):
        self.drive.sync()
        if self._ready and self._listed_copies() is not self._listing:
            self._show_copies()
        self._sync_drive_restores()

    def _listed_copies(self):
        drive = self.shell.drive
        return drive.status.listing if drive is not None else None

    def _sync_drive_restores(self):
        """Drive copies need a free Drive; local copies in the same list do not."""
        drive = self.shell.drive
        free = drive is not None and drive.status.activity is None
        for button in self._drive_restores:
            if button.has_focus() and not free:
                self.shell.win.set_focus(None)
            button.set_sensitive(free)

    def _refresh_if_idle(self):
        if (
            self._needs_refresh and self._page.get_mapped()
            and not (self._running or self._external_busy)
        ):
            self._refresh()
        return GLib.SOURCE_REMOVE

    def _sync_controls(self):
        enabled = self._ready and not (self._running or self._external_busy)
        controls = (self.commands, self.schedule, self.monthly, self.previous)
        if not enabled:
            focus = self.shell.win.get_focus()
            if focus is not None and any(focus.is_ancestor(widget) for widget in controls):
                self.shell.win.set_focus(None)
        for widget in controls:
            widget.set_sensitive(enabled)
        self.drive.set_backup_busy(not enabled)

    def _status(self, message):
        self.status.set_label(message)
        self.status.set_visible(bool(message))

    def _error(self, error, *, focus=None):
        self._status("")
        self.alert.set_text(str(error))
        if self.alert.get_mapped():
            present_feedback(self.alert, focus)

    def _run(
        self, operation, completed, *, progress="Виконується операція…", failed=None,
        inventory_changed=True,
    ):
        if self._running or self._external_busy:
            self._error("Зачекайте на завершення операції з резервними копіями.")
            return
        self._running = True
        self._sync_controls()
        self.alert.set_text("")
        self._status(progress)

        def finish(callback, value):
            self._running = False
            self._external_busy = False
            self._sync_controls()
            callback(value)

        self.shell.submit_backup(
            operation, lambda value: finish(completed, value),
            lambda error: finish(failed or self._error, error),
            inventory_changed=inventory_changed,
        )

    def _refresh(self):
        self._needs_refresh = False
        def loaded(view):
            self._display_inventory(view)
            self._status("")
            if self.shell.backup_startup_error:
                self._error(f"Щомісячну копію не створено. {self.shell.backup_startup_error}")

        self._run(
            self.shell.backup_workflow.view, loaded, progress="Завантаження списків…",
            inventory_changed=False,
        )

    def _display_inventory(self, view):
        if not self._dirty:
            self.enabled.set_active(view.enabled)
            self.retention.set_text(str(view.retention))
            self._dirty = False
        self.drive.set_schedule(view.enabled)
        self._monthly_entries = view.monthly
        self._show_copies()
        self._show_previous(view.previous)
        self._ready = True
        self._sync_controls()

    def _schedule_edited(self, *_args):
        self._dirty = True

    def _save_schedule(self):
        try:
            retention = int(self.retention.get_text())
            if retention < 1:
                raise ValueError
        except ValueError:
            self._error("Вкажіть додатну цілу кількість копій.", focus=self.retention)
            return
        enabled = self.enabled.get_active()
        workflow = self.shell.backup_workflow

        def save():
            workflow.configure(enabled, retention)
            return workflow.view()

        def saved(view):
            self._dirty = False
            self._display_inventory(view)
            self._status("Розклад збережено.")

        self._run(save, saved)

    def _show_copies(self):
        """List local monthly copies together with the copies on Drive."""
        self._listing = self._listed_copies()
        copies = copy_rows(self._monthly_entries, self._listing)
        table = self._replace_table(
            self.monthly, ("Місяць", "Дата", "Розмір (Б)", "Де зберігається", "Дії"),
            tuple(
                (copy_month(copy), f"{copy.date:%d.%m.%Y %H:%M}", str(copy.size)) for copy in copies
            ),
        )
        drive_restores = []
        for row, copy in enumerate(copies, start=1):
            marks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for text in copy_marks(copy):
                mark = Gtk.Label(label=text, halign=Gtk.Align.START)
                mark.add_css_class("status-badge-neutral")
                marks.append(mark)
            self._attach_cell(table, marks, 3, row)
            restore = action(
                self._row_commands(table, 4, row), "Відновити…",
                lambda copy=copy: self._restore_copy(copy),
            )
            if copy.local is None:
                drive_restores.append(restore)
        self._drive_restores = tuple(drive_restores)
        self._sync_drive_restores()

    def _show_previous(self, entries):
        table = self._replace_table(
            self.previous, ("Файл", "Дата", "Розмір (Б)", "Дії"),
            tuple(
                (str(entry.path), f"{entry.date:%d.%m.%Y %H:%M}", str(entry.size))
                for entry in entries
            ),
        )
        for row, entry in enumerate(entries, start=1):
            commands = self._row_commands(table, 3, row)
            action(commands, "Перемкнути…", lambda entry=entry: self._switch(entry))
            action(commands, "Видалити…", lambda entry=entry: self._delete(entry), "btn-danger")

    def _replace_table(self, container, headers, rows):
        child = container.get_first_child()
        if child is not None:
            focus = self.shell.win.get_focus()
            if focus is not None and focus.is_ancestor(child):
                self.shell.win.set_focus(None)
            container.remove(child)
        if not rows:
            container.append(Gtk.Label(label="Записів поки немає.", xalign=0, wrap=True))
            return None
        table = details_table(
            headers, rows, numeric_columns=(2,), expanding_columns=(0,),
        )
        container.append(table)
        return table

    def _row_commands(self, table, column, row):
        commands = actions()
        commands.set_margin_top(0)
        self._attach_cell(table, commands, column, row)
        return commands

    @staticmethod
    def _attach_cell(table, content, column, row):
        """Center the content in a cell that fills the row height."""
        cell = Gtk.Box()
        cell.add_css_class("details-grid-cell")
        content.set_valign(Gtk.Align.CENTER)
        cell.append(content)
        table.attach(cell, column, row, 1, 1)

    def _choose_file(self, *, save):
        title = "Зберегти резервну копію" if save else "Вибрати резервну копію"
        initial_name = "UtilityTracker-backup.sqlite3"
        try:
            file_dialog = getattr(Gtk, "FileDialog", None)
            if file_dialog is None:
                mode = Gtk.FileChooserAction.SAVE if save else Gtk.FileChooserAction.OPEN
                dialog = Gtk.FileChooserNative.new(
                    title, self.shell.win, mode, "Зберегти" if save else "Відкрити", "Скасувати",
                )
                dialog.set_modal(True)
                if save:
                    dialog.set_current_name(initial_name)
                dialog.connect("response", self._native_response, save)
                self._native_chooser = dialog
                dialog.show()
                return
            dialog = file_dialog()
            dialog.set_title(title)
            if save:
                dialog.set_initial_name(initial_name)
                dialog.save(self.shell.win, None, self._saved_path)
            else:
                dialog.open(self.shell.win, None, self._opened_path)
        except (AttributeError, GLib.Error, RuntimeError) as error:
            self._error(f"Не вдалося відкрити діалог вибору файлу. {error}")

    def _native_response(self, chooser, response, save):
        try:
            file = chooser.get_file() if response == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
            self._native_chooser = None
        if response == Gtk.ResponseType.ACCEPT:
            self._use_file(file, save=save)

    def _finish_file(self, finish, result, *, save):
        try:
            file = finish(result)
        except GLib.Error as error:
            if not GtkShellEffects._is_cancelled(error):
                self._error(f"Не вдалося вибрати файл. {error.message}")
            return
        self._use_file(file, save=save)

    def _use_file(self, file, *, save):
        path = file.get_path() if file is not None else None
        if path is None:
            self._error("Виберіть локальний файл.")
            return
        path = Path(path)
        if save:
            self._run(
                lambda: self.shell.backup_workflow.create_manual(path),
                lambda entry: self._status(f"Резервну копію збережено: {entry.path}"),
            )
        else:
            self._restore(path)

    def _saved_path(self, chooser, result):
        self._finish_file(chooser.save_finish, result, save=True)

    def _opened_path(self, chooser, result):
        self._finish_file(chooser.open_finish, result, save=False)

    def _restore(self, source):
        self._confirm_restart(
            "Відновити з резервної копії", str(getattr(source, "path", source)),
            lambda: self.shell.backup_workflow.prepare_restore(source),
        )

    def _restore_copy(self, copy):
        if copy.local is not None:
            self._restore(copy.local)
            return

        def downloaded(content):
            self._confirm_restart(
                "Відновити з резервної копії",
                f"Копія від {copy.date:%d.%m.%Y %H:%M}. {', '.join(copy_marks(copy))}.",
                lambda: self.shell.backup_workflow.prepare_restore(content),
            )

        self.drive.download(copy.remote, downloaded)

    def _switch(self, entry):
        self._confirm_restart(
            "Перемкнути базу даних", str(entry.path),
            lambda: self.shell.backup_workflow.prepare_switch(entry),
        )

    def _confirm_restart(self, title, subject, operation):
        def restart(entry):
            try:
                self.shell.restart_with_backup(entry)
            except (BackupError, OSError) as error:
                self._error(error)

        confirm_action(
            self.shell.win, title,
            (subject, "Застосунок автоматично перезапуститься. Незбережені зміни буде втрачено."),
            "Підтвердити й перезапустити", lambda: self._run(operation, restart),
        )

    def _delete(self, entry):
        def delete():
            workflow = self.shell.backup_workflow
            workflow.delete(entry)
            return workflow.view()

        def deleted(view):
            self._display_inventory(view)
            self._status(f"Базу видалено: {entry.path}")

        confirm_action(
            self.shell.win, "Видалити попередню базу",
            (
                str(entry.path),
                "Файл буде видалено. Якщо це початкова база, Qt у локальному режимі "
                "може відкрити або створити іншу базу за своїми правилами пошуку.",
            ),
            "Видалити файл", lambda: self._run(delete, deleted), destructive=True,
        )
