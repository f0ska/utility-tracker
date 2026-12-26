"""Pages shown in place of the workspace when the application could not open its database."""
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from application.backups import BackupEntry, BackupError, BackupWorkflow
from presentation.command_errors import storage_error_message
from presentation.views import PageForm


@dataclass(frozen=True)
class Recovery:
    """What a user can do after the database could not be opened."""

    message: str
    workflow: BackupWorkflow | None
    previous: tuple[BackupEntry, ...]
    restart_current: Callable[[], object] | None


class BackgroundRunner(Protocol):
    def submit[Result](
        self, operation: Callable[[], Result],
        completed: Callable[[Result], None], failed: Callable[[Exception], None],
    ) -> Any: ...


def show_first_run_failure(view: PageForm, error: Exception, retry: Callable[[], None]) -> None:
    view.start('Початкове налаштування')
    view.add_text(storage_error_message(error))
    view.add_command('Спробувати ще раз', retry, 'primary')


def show_recovery(
    view: PageForm, recovery: Recovery, *, backups: BackgroundRunner,
    restart: Callable[[BackupEntry], object], close: Callable[[], object],
) -> None:
    """Offer to restart with an earlier database, or with the one that worked before a switch."""
    view.start('Не вдалося відкрити базу даних')
    status = view.add_feedback()
    previous = recovery.previous
    if previous:
        section = view.add_section(
            'Повернення до попередньої бази', 'Застосунок перезапуститься з вибраною базою даних.',
        )
        view.choice('database', 'База даних', [(entry, str(entry.path)) for entry in previous], area=section)

    def attempt(run: Callable[[], object]) -> bool:
        try:
            run()
        except (OSError, BackupError) as error:
            status.show(storage_error_message(error))
            return False
        return True

    def cancel() -> None:
        close()

    view.add_command('Скасувати', cancel, 'secondary')
    restart_current = recovery.restart_current
    if restart_current is not None:
        def keep_current() -> None:
            attempt(restart_current)

        view.add_command(
            'Перезапустити з поточною базою', keep_current, 'secondary' if previous else 'primary',
        )
    if previous:
        workflow = recovery.workflow
        # Only the workflow of the backups can name earlier databases.
        assert workflow is not None

        def failed(error: Exception) -> None:
            status.show(storage_error_message(error))
            restore.set_enabled(True)

        def prepared(entry: BackupEntry) -> None:
            if not attempt(lambda: restart(entry)):
                restore.set_enabled(True)

        def restore_selected() -> None:
            entry = view.key('database')
            restore.set_enabled(False)
            backups.submit(lambda: workflow.prepare_switch(entry), prepared, failed)

        restore = view.add_command('Підтвердити й перезапустити', restore_selected, 'primary')
    status.show(recovery.message)
