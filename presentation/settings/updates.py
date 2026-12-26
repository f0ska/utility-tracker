"""The version of the program and the check for a newer one on the settings page."""
from collections.abc import Callable
from typing import Any, Protocol

from application.updates import RELEASE_PAGE, UpdateStatus
from presentation.updates import (
    BROWSER_FAILURE_MESSAGE,
    CHECKING_MESSAGE,
    DOWNLOAD_CAPTION,
    UP_TO_DATE_MESSAGE,
    build_message,
    check_failure_message,
    offer_message,
)
from presentation.views import PageForm


class UpdateService(Protocol):
    """Checks for a newer version; status holds what every window shows about them."""

    status: UpdateStatus

    def attach(self, view: Any) -> None: ...

    def detach(self, view: Any) -> None: ...

    def check(self) -> None: ...


class UpdateSettings:
    """The section of one window; a build that cannot be updated only says so."""

    def __init__(self, service: UpdateService, view: PageForm, *, is_shown: Callable[[], bool]):
        self._service = service
        self._view = view
        self._is_shown = is_shown
        self._commanded = False
        build = service.status.build
        self.section = view.add_section(
            'Оновлення',
            'Раз на день програма перевіряє на GitHub, чи вийшла нова версія. '
            'Без вашої команди нічого не завантажується.' if build.checks_updates else None,
        )
        self.section.add_text(build_message(build))
        self.state = self.section.add_status()
        self.alert = view.add_feedback(self.section)
        commands = self.section.add_commands()
        self._check = commands.add('Перевірити', self._check_now)
        self._download = commands.add(DOWNLOAD_CAPTION, self._open_release_page, role='primary')
        self._check.set_visible(build.checks_updates)
        self.sync()

    def _check_now(self) -> None:
        self._commanded = True
        self._service.check()

    def _open_release_page(self) -> None:
        if self._view.open_address(RELEASE_PAGE):
            self.alert.set_text('')
        else:
            self.alert.show(BROWSER_FAILURE_MESSAGE)

    def sync(self) -> None:
        """Show the current state; the window calls it after every change."""
        status = self._service.status
        message = ''
        if status.checking:
            message = CHECKING_MESSAGE
        elif status.offer is not None:
            message = offer_message(status.offer)
        elif status.up_to_date:
            message = UP_TO_DATE_MESSAGE
        self.state.set_text(message)
        self.state.set_visible(bool(message))
        self._check.set_enabled(not status.checking)
        self._download.set_visible(status.offer is not None)

        failure = '' if status.failure is None else check_failure_message(status.failure)
        reveal = False
        if self._commanded and not status.checking:
            self._commanded = False
            reveal = bool(failure) and self._is_shown()
        # Only the outcome of a command of this window may move the focus.
        if reveal:
            self.alert.show(failure)
        else:
            self.alert.set_text(failure)
