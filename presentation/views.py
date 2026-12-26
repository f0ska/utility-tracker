"""What shared screens ask of a desktop: pages, cards, form windows and the household selector.

A screen definition in presentation builds its content from these elements and never sees a
toolkit type. gtk_ui.views and qt_ui.views implement each element once.
"""
from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from presentation.command_errors import COMMAND_FAILURES, command_error_message

CLOSE_CAPTION = 'Закрити'

CommandRole = Literal['primary', 'secondary', 'warning', 'danger']


class Command(Protocol):
    """A button whose state the screen changes later."""

    def set_enabled(self, enabled: bool) -> None: ...

    def set_visible(self, visible: bool) -> None: ...

    def set_caption(self, caption: str) -> None: ...


class FormArea(Protocol):
    """Fields, texts and tables of a form in reading order."""

    def add_text(self, text: str) -> None: ...

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None: ...

    def add_section(self, title: str | None = None) -> 'FormArea':
        """Add a nested area; without a title it marks content that is replaced later."""
        ...

    def clear(self) -> None:
        """Remove the content. Take the values of its fields before."""
        ...


class Editor(ABC):
    """A form window. It keeps its commands when the selected household changes."""

    def __init__(self, on_success: Callable[[], None]):
        self.on_success = on_success

    @property
    @abstractmethod
    def body(self) -> FormArea: ...

    # Fields are addressed by the key the screen gives them

    @abstractmethod
    def entry(
        self, key: Hashable, caption: str, initial: object = '', *,
        area: FormArea | None = None, read_only: bool = False,
    ) -> Any:
        """Add a text field to an area of this form, or to its body."""

    @abstractmethod
    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None,
    ) -> Any:
        """Add a drop-down; without items it states that nothing can be chosen."""

    @abstractmethod
    def number(self, key: Hashable, caption: str, *, lower: int, upper: int) -> None:
        """Add a whole-number field with buttons, starting at its lower limit."""

    @abstractmethod
    def raise_limit(self, key: Hashable, upper: int) -> None:
        """Allow larger values of a number; a limit never goes down."""

    @abstractmethod
    def text(self, key: Hashable) -> str: ...

    @abstractmethod
    def key(self, key: Hashable) -> Any:
        """Return the key of the selected item. Raise ValueError when there is none."""

    @abstractmethod
    def value(self, key: Hashable) -> int: ...

    @abstractmethod
    def take(self, key: Hashable) -> str:
        """Forget a text field whose area is about to be cleared and return its raw text."""

    @abstractmethod
    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        """Call back after each change of a text or number field."""

    # Commands

    @abstractmethod
    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> Command:
        """Add a footer command after the previous ones."""

    def action(
        self, caption: str, callback: Callable[[], object], *, close: bool = True, role: CommandRole | None = None,
    ) -> Any:
        """Add a command that reports its failure in the form and otherwise can finish it."""
        def submit() -> None:
            try:
                callback()
            except COMMAND_FAILURES as error:
                self.report(error)
                return
            self.clear_error()
            if close:
                self.on_success()
                self.close()

        return self.add_command(caption, submit, role or ('primary' if close else 'secondary'))

    def report(self, error: Exception) -> None:
        self.show_error(command_error_message(error))

    @abstractmethod
    def show_error(self, message: str) -> None:
        """Show the message in the form, scroll to it and move the focus there."""

    @abstractmethod
    def clear_error(self) -> None: ...

    # Window

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @abstractmethod
    def present(self) -> None:
        """Open the window with the focus in its first field, or on its first command."""

    @abstractmethod
    def close(self) -> None: ...


class Card(Protocol):
    """One record: texts, commands at its end and rarer commands behind its menu."""

    def add_text(self, text: str) -> None: ...

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = 'secondary',
    ) -> None: ...

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
    ) -> None: ...


class CardArea(Protocol):
    def add_text(self, text: str) -> None: ...

    def add_card(self, title: str) -> Card: ...


class Page(ABC):
    """A page of the main window. Its commands may return a form, which the page opens."""

    @abstractmethod
    def start(self, title: str) -> None:
        """Replace the whole page by its heading; the content follows."""

    @abstractmethod
    def add_text(self, text: str) -> None:
        """State something about the whole page below its heading."""

    @abstractmethod
    def add_card(self, title: str) -> Card: ...

    @abstractmethod
    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[CardArea, ...]: ...

    @abstractmethod
    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = 'secondary',
    ) -> None:
        """Add a command beside the heading."""

    @abstractmethod
    def new_editor(self, title: str, on_success: Callable[[], None], *, dismiss: str = CLOSE_CAPTION) -> Editor:
        """Create a form over the main window with its dismissal as the first command."""

    @abstractmethod
    def show_error(self, message: str) -> None: ...

    @abstractmethod
    def clear_error(self) -> None: ...

    def invoke(self, callback: Callable[[], Any]) -> None:
        """Run a page command and open the form it returns; report its failure on the page."""
        try:
            editor = callback()
            self.clear_error()
            if editor is not None:
                editor.present()
        except COMMAND_FAILURES as error:
            self.show_error(command_error_message(error))


@dataclass(frozen=True)
class SelectorItem:
    """A row of the household selector; one without a caption separates the others."""

    key: Hashable
    caption: str
    selectable: bool = True


class SelectorView(ABC):
    """The household selector of the sidebar. Each show call replaces what it showed."""

    @abstractmethod
    def show_command(self, caption: str, callback: Callable[[], None]) -> None:
        """Offer one command in place of the selector."""

    @abstractmethod
    def show_items(
        self, items: Sequence[SelectorItem], selected: Hashable, on_select: Callable[[Any], None],
    ) -> None: ...

    @abstractmethod
    def select(self, key: Hashable) -> None:
        """Mark a row without calling on_select."""

    @abstractmethod
    def show_error(self, message: str) -> None: ...
