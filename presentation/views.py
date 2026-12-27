"""What shared screens ask of a desktop: pages, cards, form windows and the household selector.

A screen definition in presentation builds its content from these elements and never sees a
toolkit type. gtk_ui.views and qt_ui.views implement each element once.
"""
from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from application.desktop.contract import ValidationError
from presentation.command_errors import COMMAND_FAILURES, command_error_message

CLOSE_CAPTION = 'Закрити'
RESET_FILTERS_CAPTION = 'Скинути'
EXPAND_FILTERS_CAPTION = 'Розгорнути'
COLLAPSE_FILTERS_CAPTION = 'Згорнути'

CommandRole = Literal['primary', 'secondary', 'warning', 'danger']
NoticeTone = Literal['warning', 'danger']
AreaRhythm = Literal['fields', 'groups', 'options']

# These workflow problems say more about the typed amount than their error does.
_AMOUNT_FIELDS = ('payment.custom_amount', 'balance_adjustment.amount')


class Command(Protocol):
    """A button whose state the screen changes later."""

    def set_enabled(self, enabled: bool) -> None: ...

    def set_visible(self, visible: bool) -> None: ...

    def set_caption(self, caption: str) -> None: ...

    def remove(self) -> None:
        """Take the command away; one kept by a caller does nothing visible afterwards."""
        ...


class Text(Protocol):
    """A text or notice whose content the screen changes later."""

    def set_text(self, text: str) -> None: ...

    def set_visible(self, visible: bool) -> None: ...


class CommandGroup(Protocol):
    """Commands beside each other that come and go while the page around them stays still."""

    def add(self, caption: str, callback: Callable[[], None], *, role: CommandRole = 'secondary') -> Command:
        """Add a command. Hiding or disabling it takes its focus away without moving it elsewhere."""
        ...

    def set_enabled(self, enabled: bool) -> None: ...


class Feedback(Protocol):
    """The outcome of the last failed operation; without a text it takes no space."""

    def set_text(self, text: str) -> None:
        """Replace the text and leave the focus and the scroll position alone."""
        ...

    def show(self, text: str, *, focus: Hashable | None = None) -> None:
        """Show the text and scroll to it; focus it or the field to correct."""
        ...


class FormArea(Protocol):
    """Fields, texts and tables of a form in reading order."""

    def add_text(self, text: str, *, link: str | None = None) -> Text:
        """Add a text. Where it contains the address given as link, the address opens the browser."""
        ...

    def add_status(self) -> Text:
        """Add a line for what is running or was done; it never takes the focus."""
        ...

    def add_commands(self) -> CommandGroup: ...

    def add_heading(self, text: str) -> None: ...

    def add_notice(self, text: str = '', *, tone: NoticeTone = 'warning') -> Text:
        """Add a highlighted message that takes keyboard focus and is announced."""
        ...

    def add_command(self, caption: str, callback: Callable[[], None]) -> Command:
        """Add a command that belongs to the content rather than to the footer."""
        ...

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None:
        """Add a table. Without headings the first column names the rows."""
        ...

    def add_section(self, title: str | None = None, *, rhythm: AreaRhythm = 'fields') -> 'FormArea':
        """Add a nested area; without a title it marks content that is replaced or hidden later.

        An area of groups keeps its sections as far apart as those of the whole form, and an
        area of options keeps its lines close.
        """
        ...

    def set_visible(self, visible: bool) -> None: ...

    def set_enabled(self, enabled: bool) -> None:
        """Disabling takes the focus away from its fields without moving it elsewhere."""
        ...

    def clear(self) -> None:
        """Remove the content. Take the values of its fields before."""
        ...


class Form(ABC):
    """Fields in sections and the commands below them."""

    def __init__(self) -> None:
        # Keys of the fields the workflow names in its validation problems.
        self._field_keys: dict[str, Hashable] = {}

    @abstractmethod
    def add_section(self, title: str, description: str | None = None) -> FormArea:
        """Add a section before the footer commands."""

    # Fields are addressed by the key the screen gives them

    @abstractmethod
    def entry(
        self, key: Hashable, caption: str, initial: object = '', *,
        area: FormArea | None = None, read_only: bool = False, field_key: str | None = None,
        hint: str | None = None, digits: bool = False,
    ) -> Any:
        """Add a text field to an area of this form, or to the body of a form window.

        A validation problem the workflow reports for field_key returns the focus to it.
        """

    @abstractmethod
    def set_text(self, key: Hashable, text: str) -> None:
        """Replace the text of a field; watch stays silent."""

    @abstractmethod
    def set_caption(self, key: Hashable, caption: str) -> None: ...

    @abstractmethod
    def on_enter(self, key: Hashable, callback: Callable[[], None]) -> None:
        """Call back when Enter is pressed in a text field."""

    @abstractmethod
    def choice(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable = None, *,
        area: FormArea | None = None, empty: str | None = None, hint: str | None = None,
    ) -> Any:
        """Add a drop-down; without items it states that nothing can be chosen, or the given reason."""

    @abstractmethod
    def replace_choices(self, key: Hashable, items: Iterable[tuple[Hashable, str]], selected: Hashable) -> None:
        """Offer other items; the first is selected when the given one is not among them."""

    @abstractmethod
    def select(self, key: Hashable, selected: Hashable) -> None:
        """Select an item of a drop-down; one that is not offered changes nothing."""

    @abstractmethod
    def check(self, key: Hashable, caption: str, checked: bool, *, area: FormArea | None = None) -> None:
        """Add a check box below its caption."""

    @abstractmethod
    def option(self, key: Hashable, caption: str, checked: bool = False, *, area: FormArea | None = None) -> None:
        """Add a check box followed by its caption, for a list of options."""

    @abstractmethod
    def set_checked(self, key: Hashable, checked: bool) -> None:
        """Switch a check box; watch stays silent."""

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
    def selected(self, key: Hashable) -> Any:
        """Return the key of the selected item, or None when there is none."""

    @abstractmethod
    def checked(self, key: Hashable) -> bool: ...

    @abstractmethod
    def value(self, key: Hashable) -> int: ...

    @abstractmethod
    def take(self, key: Hashable) -> Any:
        """Forget a field whose area is about to be cleared; return its raw text, selected key or state."""

    @abstractmethod
    def set_enabled(self, key: Hashable, enabled: bool) -> None: ...

    @abstractmethod
    def watch(self, key: Hashable, callback: Callable[[], None]) -> None:
        """Call back after the user changes a field; replace_choices and select stay silent."""

    # Commands

    @abstractmethod
    def add_command(self, caption: str, callback: Callable[[], None], role: CommandRole) -> Command:
        """Add a footer command after the previous ones."""


class Editor(Form):
    """A form window. It keeps its commands when the selected household changes."""

    def __init__(self, on_success: Callable[[], None]):
        super().__init__()
        self.on_success = on_success

    @property
    @abstractmethod
    def body(self) -> FormArea: ...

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
        problems = error.fields if isinstance(error, ValidationError) else ()
        problem = next((problem for problem in problems if problem.field in self._field_keys), None)
        if problem is None:
            self.show_error(command_error_message(error))
            return
        message = problem.message if problem.field in _AMOUNT_FIELDS else command_error_message(error)
        self.show_error(message, focus=self._field_keys[problem.field])

    @abstractmethod
    def show_error(self, message: str, *, focus: Hashable | None = None) -> None:
        """Show the message in the form and scroll to it; focus it or the field to correct."""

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
    """One record: texts, tables, a row of commands and rarer commands behind its menu."""

    def add_text(self, text: str, *, strong: bool = False) -> None: ...

    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = 'secondary', label: str | None = None,
    ) -> None:
        """Add a command; label names it for assistive tools when captions repeat."""
        ...

    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, destructive: bool = False,
        enabled: bool = True,
    ) -> None: ...

    def add_menu_separator(self) -> None: ...

    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> None: ...


class CardArea(Protocol):
    def add_text(self, text: str) -> None: ...

    def add_card(self, title: str, *, compact: bool = False) -> Card: ...


@dataclass(frozen=True)
class Filter:
    """A drop-down that narrows records; its first item shows all of them."""

    key: str
    caption: str
    items: Sequence[tuple[str, str]]
    selected: str


class FilteredCards(CardArea, Protocol):
    """Cards below a card of filters that fold away."""

    def set_summary(self, count: str, summary: str, *, active: bool) -> None:
        """State the choice beside the title; an active one can be reset."""
        ...

    def clear(self) -> None:
        """Remove the cards and texts below the filters."""
        ...


@dataclass(frozen=True)
class Badges:
    """A table cell of short marks below each other."""

    captions: tuple[str, ...]


Cell = str | Badges


class Table(Protocol):
    """A table of records, its rows numbered from 0.

    The last column belongs to the commands of the rows when each row has one cell less than the headings.
    """

    def add_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *, label: str,
    ) -> None: ...

    def add_menu_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        destructive: bool = False,
    ) -> None: ...

    def add_row_command(
        self, row: int, key: Hashable, caption: str, callback: Callable[[], None], *,
        role: CommandRole = 'secondary',
    ) -> Command:
        """Add one of the commands beside each other in the last column; the screen can disable it."""
        ...


class Listing(Protocol):
    """Records under a heading and filters. Each show call replaces the previous content."""

    def add_filter(
        self, key: Hashable, caption: str, items: Iterable[tuple[Hashable, str]], selected: Hashable,
        on_change: Callable[[Any], None],
    ) -> None: ...

    def set_filters_caption(self, caption: str) -> None: ...

    def show_text(self, text: str) -> None: ...

    def show_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> Table: ...


class Page(ABC):
    """A page of the main window. Its commands may return a form, which the page opens."""

    @abstractmethod
    def start(self, title: str, *, parent_title: str | None = None) -> None:
        """Replace the whole page by its heading; the content follows."""

    @abstractmethod
    def add_text(self, text: str) -> None:
        """State something about the whole page below its heading."""

    @abstractmethod
    def add_heading(self, text: str) -> None:
        """Name the table that follows outside a card."""

    @abstractmethod
    def add_card(self, title: str | None = None, *, compact: bool = False, long_menu: bool = False) -> Card:
        """Add a card; a compact one has no space around its title. A long menu scrolls."""

    @abstractmethod
    def add_progress(self, completed: int, total: int, caption: str) -> None: ...

    @abstractmethod
    def add_step(
        self, key: Hashable, title: str, description: str, *, status: str, done: bool,
        caption: str, callback: Callable[[], Editor | None],
    ) -> None:
        """Add one step of a guide: its status, what it is for and the command that leads to it."""

    @abstractmethod
    def add_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[str]], *, expanding_columns: Sequence[int] = (),
    ) -> Table: ...

    @abstractmethod
    def add_listing(self, title: str, *, expanded: bool, on_expanded: Callable[[bool], None]) -> Listing:
        """Add records whose filters are folded away unless expanded."""

    @abstractmethod
    def add_filtered_cards(
        self, title: str, filters: Sequence[Filter], on_change: Callable[[str, str], None],
    ) -> FilteredCards:
        """Add cards whose filters are folded away; the callback receives the key and the choice of a filter."""

    @abstractmethod
    def add_tabs(
        self, titles: Sequence[str], selected: int, on_select: Callable[[int], None],
    ) -> tuple[CardArea, ...]: ...

    @abstractmethod
    def add_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = 'secondary', enabled: bool = True,
    ) -> None:
        """Add a command beside the heading."""

    @abstractmethod
    def add_body_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None], *,
        role: CommandRole = 'secondary',
    ) -> None:
        """Add a command below the texts of the page."""

    @abstractmethod
    def add_menu_command(
        self, key: Hashable, caption: str, callback: Callable[[], Editor | None],
    ) -> None:
        """Add a rarer command behind the menu beside the heading."""

    @abstractmethod
    def new_editor(
        self, title: str, on_success: Callable[[], None], *, dismiss: str | None = CLOSE_CAPTION,
        over: Editor | None = None,
    ) -> Editor:
        """Create a form over the main window, or over another form.

        Its dismissal is the first command; without one the window frame closes it.
        """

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


class Records(Protocol):
    """Records under a heading of a page form. Each show call replaces the previous content."""

    def show_text(self, text: str) -> None: ...

    def show_table(
        self, headers: Sequence[str], rows: Iterable[Sequence[Cell]], *,
        numeric_columns: Sequence[int] = (), expanding_columns: Sequence[int] = (),
    ) -> Table: ...

    def set_visible(self, visible: bool) -> None: ...

    def set_enabled(self, enabled: bool) -> None:
        """Disabling takes the focus away from its commands without moving it elsewhere."""
        ...


class PageForm(Form):
    """Fields on a page of the main window. Its content stays and changes in place."""

    @abstractmethod
    def start(self, title: str) -> None:
        """Set the heading; the content follows once."""

    @abstractmethod
    def add_text(self, text: str) -> None:
        """State something about the whole page below its heading."""

    @abstractmethod
    def add_status(self) -> Text:
        """Add a line between the sections for what is running or was done; it never takes the focus."""

    @abstractmethod
    def add_feedback(self, area: FormArea | None = None) -> Feedback:
        """Add the place of failures at the end of an area, or between the sections."""

    @abstractmethod
    def add_records(self, title: str) -> Records: ...

    @abstractmethod
    def confirm(
        self, title: str, details: Sequence[str], caption: str, run: Callable[[], None], *,
        destructive: bool = False,
    ) -> None:
        """Ask in a window before running; its dismissal has the focus."""

    @abstractmethod
    def choose_file(
        self, title: str, chosen: Callable[[Path], None], failed: Callable[[str], None], *,
        save_as: str | None = None,
    ) -> None:
        """Ask for an existing file, or for the place of a new one with a suggested name.

        Nothing is called when the user dismisses the request.
        """

    @abstractmethod
    def open_address(self, url: str) -> bool:
        """Open a page in the browser; return whether that was possible."""


class PageTabs(ABC):
    """Pages of one route, each behind its tab. Every start call shows a page from its top."""

    @property
    @abstractmethod
    def pages(self) -> Mapping[str, Page]: ...

    @abstractmethod
    def add_page(self, key: str, title: str) -> Page: ...

    @abstractmethod
    def show(self, key: str) -> None: ...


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
