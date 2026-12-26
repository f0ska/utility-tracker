"""The settings page and what a desktop supplies to it."""
from collections.abc import Callable
from dataclasses import dataclass

from application.backups import BackupEntry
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
    # Only a program file that the user can move has one.
    menu: MenuEntry | None = None


class SettingsScreen:
    def __init__(self, services: SettingsServices, view: PageForm, *, is_shown: Callable[[], bool]):
        self.view = view
        view.start('Налаштування')
        _add_appearance(services, view)
        self.updates = UpdateSettings(services.updates, view, is_shown=is_shown)
        self.menu = None if services.menu is None else MenuSettings(services.menu, view)
        self.backups = BackupSettings(services.backups, view, restart=services.restart, is_shown=is_shown)

    def open(self) -> None:
        if self.menu is not None:
            # Another window or copy of the program may have changed the entry.
            self.menu.sync()
        self.backups.open()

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
