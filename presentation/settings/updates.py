"""The version of the program, the check for a newer one and its installation on the settings page."""
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from application.updates import RELEASE_PAGE, InstallStage, UpdateStatus
from presentation.updates import (
    BROWSER_FAILURE_MESSAGE,
    CHECKING_MESSAGE,
    UP_TO_DATE_MESSAGE,
    UpdateCommand,
    build_message,
    check_failure_message,
    repair_message,
    update_commands,
    update_failure_message,
    update_message,
)
from presentation.views import PageForm


class UpdateService(Protocol):
    """Checks and installation; status holds what every window shows about them."""

    status: UpdateStatus
    # The folder of the database copies made before updates.
    copies: Path

    def attach(self, view: Any) -> None: ...

    def detach(self, view: Any) -> None: ...

    def check(self) -> None: ...

    def install(self) -> None: ...

    def restart(self) -> None: ...


class UpdateSettings:
    """The section of one window; a build that cannot be updated only says so."""

    def __init__(self, service: UpdateService, view: PageForm, *, is_shown: Callable[[], bool]):
        self._service = service
        self._view = view
        self._is_shown = is_shown
        self._commanded = False
        status = service.status
        build = status.build
        self.section = view.add_section(
            'Оновлення',
            'Раз на день програма перевіряє на GitHub, чи вийшла нова версія. '
            'Без вашої команди нічого не завантажується.' if build.checks_updates else None,
        )
        self.section.add_text(build_message(build))
        if build.checks_updates and status.installable:
            self.section.add_text(
                f'Перед оновленням програма зберігає копію бази даних у папці {service.copies}. '
                'Її можна повернути командою «Відновити з файлу…».'
            )
        self.state = self.section.add_status()
        self.alert = view.add_feedback(self.section)
        commands = self.section.add_commands()
        self._check = commands.add('Перевірити', lambda: self._command(service.check))
        self._check.set_visible(build.checks_updates)
        # The release page is only the way out of a failure where the program installs a version itself.
        page_role = 'secondary' if status.installable else 'primary'
        self._commands = {
            UpdateCommand.RELEASE_PAGE: commands.add(
                UpdateCommand.RELEASE_PAGE.value, self._open_release_page, role=page_role,
            ),
            **{
                command: commands.add(command.value, lambda run=run: self._command(run), role='primary')
                for command, run in (
                    (UpdateCommand.INSTALL, service.install), (UpdateCommand.RETRY, service.install),
                    (UpdateCommand.RESTART, service.restart),
                )
            },
        }
        self.sync()

    def _command(self, run: Callable[[], None]) -> None:
        self._commanded = True
        run()

    def _open_release_page(self) -> None:
        if self._view.open_address(RELEASE_PAGE):
            self.sync()
        else:
            self.alert.show(BROWSER_FAILURE_MESSAGE)

    def sync(self) -> None:
        """Show the current state; the window calls it after every change."""
        status = self._service.status
        message = ' '.join(filter(None, (update_message(status), repair_message(status))))
        if status.checking and status.stage is None:
            message = CHECKING_MESSAGE
        elif not message and status.up_to_date:
            message = UP_TO_DATE_MESSAGE
        self.state.set_text(message)
        self.state.set_visible(bool(message))
        self._check.set_enabled(not status.checking and status.stage is None)
        shown = update_commands(status)
        for command, control in self._commands.items():
            control.set_visible(command in shown)

        failure = update_failure_message(status)
        if status.failure is not None:
            failure = check_failure_message(status.failure)
        reveal = False
        running = status.checking or status.stage in (InstallStage.DOWNLOADING, InstallStage.COPYING)
        if self._commanded and not running:
            self._commanded = False
            reveal = bool(failure) and self._is_shown()
        # Only the outcome of a command of this window may move the focus.
        if reveal:
            self.alert.show(failure)
        else:
            self.alert.set_text(failure)
