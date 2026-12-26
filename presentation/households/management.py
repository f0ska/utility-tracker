"""Creation, archiving, restoring and deletion of households."""
from collections.abc import Callable

from application.desktop.interfaces import DesktopWorkflows
from core.households import (
    HouseholdArchiveError,
    HouseholdContext,
    PendingFinalReading,
)
from core.metering_records import HouseholdManagementRow
from presentation.views import Editor, Page

from .selection import NEW_HOUSEHOLD_CAPTION


def household_creation_editor(
    view: Page, create: Callable[[str, str | None], object], on_success: Callable[[], None],
) -> Editor:
    editor = view.new_editor('Нова оселя', on_success)
    editor.entry('name', 'Назва оселі')
    editor.entry('address', 'Адреса (необов’язково)')
    editor.action(NEW_HOUSEHOLD_CAPTION, lambda: create(editor.text('name'), editor.text('address').strip() or None))
    return editor


class HouseholdManagementScreen:
    def __init__(
        self, workflows: DesktopWorkflows, view: Page, on_success: Callable[[], None], *,
        open_final_period: Callable[[PendingFinalReading], None],
    ):
        self.workflows = workflows
        self.view = view
        self.on_success = on_success
        self.open_final_period = open_final_period

    def refresh(self) -> None:
        view = self.view
        view.start('Керування оселями')
        context = self.workflows.context
        assert context is not None
        view.add_command('new', NEW_HOUSEHOLD_CAPTION, lambda: self.new(context), role='primary')
        records = self.workflows.list_household_management()
        if not records:
            view.add_text('Осель ще немає.')
        for household in records:
            identity = household.household_id
            card = view.add_card(household.name)
            card.add_text('Архівна оселя' if household.archived else 'Активна оселя')
            if household.address:
                card.add_text(household.address)
            if household.archived:
                card.add_command((identity, 'restore'), 'Відновити', lambda row=household: self.restore(context, row))
            else:
                card.add_command((identity, 'archive'), 'Архівувати', lambda row=household: self.archive(context, row))
            card.add_command((identity, 'delete'), 'Видалити', lambda row=household: self.delete(context, row),
                             role='danger')

    def changed(self) -> None:
        self.refresh()
        self.on_success()

    def new(self, context: HouseholdContext) -> Editor:
        return household_creation_editor(
            self.view, lambda name, address: self.workflows.create_household(context, name, address), self.changed,
        )

    def archive(self, context: HouseholdContext, household: HouseholdManagementRow) -> Editor:
        editor = self.view.new_editor('Архівувати оселю', self.changed)
        editor.body.add_text(f'«{household.name}» зникне з перемикача осель. Її записи збережуться.')
        pending: PendingFinalReading | None = None

        def navigate() -> None:
            if not editor.is_open or pending is None:
                return
            self.workflows.validate_archive_final_reading(context, pending)
            self.open_final_period(pending)
            editor.close()

        readings = editor.action('Відкрити показники', navigate, close=False)
        readings.set_visible(False)

        def submit() -> None:
            nonlocal pending
            if not editor.is_open:
                return
            pending = None
            readings.set_visible(False)
            try:
                self.workflows.archive_household(context, household.household_id)
            except HouseholdArchiveError as error:
                blocked = error.pending
                if (error.household_id == household.household_id and blocked is not None
                        and blocked.actionable and blocked.service_id):
                    pending = blocked
                    readings.set_caption(f'Відкрити показники за {blocked.month}')
                    readings.set_visible(True)
                destination = 'Відкрийте розділ «Лічильники» або введіть кінцеві показники.' if error.final_month else (
                    'Відкрийте розділ «Послуги» цієї оселі.'
                )
                raise ValueError(f'{error}. {destination}') from error

        editor.action('Архівувати', submit, role='warning')
        return editor

    def restore(self, context: HouseholdContext, household: HouseholdManagementRow) -> None:
        self.workflows.restore_household(context, household.household_id)
        self.changed()

    def delete(self, context: HouseholdContext, household: HouseholdManagementRow) -> Editor:
        editor = self.view.new_editor('Видалити оселю', self.changed)
        editor.body.add_text(
            f'Назавжди видалити «{household.name}»? Видалити можна лише оселю без пов’язаних записів.'
        )
        editor.action(
            'Видалити',
            lambda: self.workflows.delete_household(context, household.household_id, confirmed=True),
            role='danger',
        )
        return editor
