"""Failures of catalogue forms in the words of the user."""
from collections.abc import Callable
from typing import Any

from core.households import HouseholdConflictError
from presentation.command_errors import command_error_message, is_user_text
from presentation.views import CommandRole, Editor

CHANGED = 'Дані змінилися. Відкрийте форму знову.'
SAVE_FAILED = 'Не вдалося зберегти дані каталогу. Перевірте вибрані значення та повторіть спробу.'


def catalogue_call[ResultT](
    callback: Callable[[], ResultT], *, conflict: str | None = CHANGED, refused: str | None = None,
) -> ResultT:
    """Run a catalogue operation; explain its refusal, by the given text when there is one.

    Without a conflict text a conflict explains itself.
    """
    try:
        return callback()
    except ValueError as error:
        message = (conflict if isinstance(error, HouseholdConflictError) else refused) or command_error_message(error)
        raise ValueError(message if is_user_text(message) else SAVE_FAILED) from error


def save_action(
    editor: Editor, caption: str, callback: Callable[[], object], *, role: CommandRole | None = None,
) -> Any:
    """Add the command that saves a catalogue form and closes it."""
    return editor.action(caption, lambda: catalogue_call(callback), role=role)
