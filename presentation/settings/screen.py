"""The settings page and what a desktop supplies to it."""
from collections.abc import Callable
from dataclasses import dataclass

from application.backups import BackupEntry
from application.desktop.contract import ConflictError, ValidationError
from application.desktop.interfaces import DesktopReportingSettingsWorkflows
from presentation.appearance import THEME_CHOICES, AppearancePreference, ThemeMode
from presentation.views import PageForm

from .backups import BackupService, BackupSettings
from .menu import MenuEntry, MenuSettings
from .updates import UpdateService, UpdateSettings


@dataclass(frozen=True)
class SettingsServices:
    theme: AppearancePreference
    apply_theme: Callable[[ThemeMode], None]
    backups: BackupService
    # Start the application again with another database; raises BackupError or OSError.
    restart: Callable[[BackupEntry], object]
    updates: UpdateService
    reporting: DesktopReportingSettingsWorkflows
    # Only a program file that the user can move has one.
    menu: MenuEntry | None = None


REPORTING_OFFSET_HINT = (
    'Відлік від 1-го числа місяця після звітного за київським часом. Мінус відкриває подання раніше, '
    'плюс — пізніше, 0 — першого числа.'
)


class SettingsScreen:
    def __init__(
        self, services: SettingsServices, view: PageForm, *, is_shown: Callable[[], bool],
        on_reporting_changed: Callable[[], None],
    ):
        self.view = view
        view.start('Налаштування')
        _add_appearance(services, view)
        self._reporting = services.reporting
        self._reporting_form = self._reporting.reporting_offset_form()
        section = view.add_section(
            'Подання показників', 'Загальне зміщення діє для постачальників, які його успадковують.',
        )
        view.entry(
            'reporting_offset', 'Загальне зміщення (дні)', self._reporting_form.days,
            area=section, hint=REPORTING_OFFSET_HINT,
        )
        self._reporting_feedback = view.add_feedback(section)
        self._reporting_status = section.add_status()

        def save_reporting_offset() -> None:
            try:
                self._reporting_form = self._reporting.submit_reporting_offset(
                    self._reporting_form, view.text('reporting_offset'),
                )
            except ConflictError:
                self._show_reporting_status('')
                self._reporting_feedback.show('Налаштування змінилися. Відкрийте сторінку налаштувань знову.')
                return
            except ValidationError as error:
                self._show_reporting_status('')
                self._reporting_feedback.show(str(error), focus='reporting_offset')
                return
            view.set_text('reporting_offset', str(self._reporting_form.days))
            self._reporting_feedback.set_text('')
            self._show_reporting_status('Зміщення збережено.')
            on_reporting_changed()

        section.add_commands().add('Зберегти зміщення', save_reporting_offset, role='primary')
        view.on_enter('reporting_offset', save_reporting_offset)
        self.updates = UpdateSettings(services.updates, view, is_shown=is_shown)
        self.menu = None if services.menu is None else MenuSettings(services.menu, view)
        self.backups = BackupSettings(services.backups, view, restart=services.restart, is_shown=is_shown)

    def open(self) -> None:
        self._reporting_form = self._reporting.reporting_offset_form()
        self.view.set_text('reporting_offset', str(self._reporting_form.days))
        self._show_reporting_status('')
        self._reporting_feedback.set_text('')
        if self.menu is not None:
            # Another window or copy of the program may have changed the entry.
            self.menu.sync()
        self.backups.open()

    def _show_reporting_status(self, message: str) -> None:
        self._reporting_status.set_text(message)
        self._reporting_status.set_visible(bool(message))

    def close(self) -> None:
        """Stop following the backups when the window goes away."""
        self.backups.close()


def _add_appearance(services: SettingsServices, view: PageForm) -> None:
    section = view.add_section('Оформлення')
    view.choice('theme', 'Тема', THEME_CHOICES, services.theme.mode, area=section)
    error = view.add_feedback()

    def changed() -> None:
        mode = view.selected('theme')
        if mode is None or mode == services.theme.mode:
            return
        try:
            services.theme.save(mode)
        except OSError:
            view.select('theme', services.theme.mode)
            error.show('Не вдалося зберегти тему. Спробуйте ще раз.')
            return
        services.apply_theme(mode)
        error.set_text('')

    view.watch('theme', changed)
