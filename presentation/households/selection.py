"""The household selector of the sidebar."""
from collections.abc import Callable
from typing import Any

from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdError
from presentation.command_errors import command_error_message
from presentation.views import SelectorItem, SelectorView

MANAGEMENT_CHOICE = 'household-management'
NEW_HOUSEHOLD_CAPTION = 'Додати оселю'
_SEPARATOR = object()


def has_selected_household(workflows: object) -> bool:
    context = getattr(workflows, 'context', None)
    return context is not None and context.household_id is not None


class HouseholdSelector:
    def __init__(
        self, workflows: DesktopWorkflows, view: SelectorView, on_success: Callable[[], None], *,
        open_management: Callable[[], None], open_create: Callable[[], None],
    ):
        self.workflows = workflows
        self.view = view
        self.on_success = on_success
        self.open_management = open_management
        self.open_create = open_create
        self._selected: str | None = None

    def refresh(self, *, managing: bool = False, on_management_page: bool = False) -> None:
        if not self.workflows.list_household_management():
            self.view.show_command(NEW_HOUSEHOLD_CAPTION, self.open_create)
            return
        items = [SelectorItem(household.household_id, household.name) for household in self.workflows.list_households()]
        if items:
            items.append(SelectorItem(_SEPARATOR, '', selectable=False))
        items.append(SelectorItem(MANAGEMENT_CHOICE, 'Керування оселями'))
        if managing:
            self._selected = MANAGEMENT_CHOICE if on_management_page else None
        else:
            context = self.workflows.context
            self._selected = context.household_id if context else None
        if self._selected is None:
            items.insert(0, SelectorItem(None, 'Оберіть оселю', selectable=False))
        self.view.show_items(items, self._selected, self.select)

    def select(self, key: Any) -> None:
        if key == self._selected:
            return
        try:
            if key == MANAGEMENT_CHOICE:
                self.open_management()
                return
            self.workflows.select_household(key)
        except HouseholdError as error:
            self.view.select(self._selected)
            self.view.show_error(command_error_message(error))
            return
        self.on_success()
