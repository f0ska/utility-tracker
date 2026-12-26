"""The program in the application menu of the system on the settings page."""
from pathlib import Path
from typing import Protocol

from presentation.views import PageForm


class MenuEntry(Protocol):
    """The entry that starts this copy of the program."""

    # The folder of the user's data, which holds the entry and its icon.
    folder: Path

    def is_current(self) -> bool: ...

    def add(self) -> None:
        """Add the entry or replace the one of another copy; raise OSError on failure."""
        ...


class MenuSettings:
    def __init__(self, entry: MenuEntry, view: PageForm):
        self._entry = entry
        section = view.add_section(
            'Меню програм',
            'Програму можна запускати з меню програм під назвою «Комуналка». '
            'Якщо ви перемістите її файл, додайте її туди знову.',
        )
        self._state = section.add_status()
        self.alert = view.add_feedback(section)
        self._add = section.add_commands().add('Додати в меню програм', self._add_entry, role='primary')
        self.sync()

    def sync(self) -> None:
        current = self._entry.is_current()
        self._state.set_text('Програму додано в меню програм.' if current else '')
        self._state.set_visible(current)
        self._add.set_visible(not current)
        if current:
            self.alert.set_text('')

    def _add_entry(self) -> None:
        try:
            self._entry.add()
        except OSError:
            self.alert.show(
                'Не вдалося додати програму в меню програм. Перевірте, чи є вільне місце на диску '
                f'і чи доступна для запису папка {self._entry.folder}.'
            )
        self.sync()
