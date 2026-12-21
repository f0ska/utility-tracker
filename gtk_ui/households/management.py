"""Household management."""
# pyright: reportMissingImports=false
from collections.abc import Callable

from application.desktop.interfaces import DesktopWorkflows
from core.households import (
    HouseholdArchiveError,
    PendingFinalReading,
)
from gtk_ui.controls import label
from gtk_ui.form_style import (
    FormPage,
    section,
)

from .page import HouseholdPage
from .workspace import add_household_editor


class GtkHouseholdManagement(HouseholdPage):
    def __init__(
        self, workflows: DesktopWorkflows, on_success: Callable[[], None], *,
        open_final_period: Callable[[PendingFinalReading], None] | None = None,
    ):
        super().__init__(workflows, on_success, scrollable=False)
        self.open_final_period = open_final_period
        page = FormPage('')
        self.box = page.body
        self.box.set_spacing(24)
        self.widget = page.widget

    def refresh(self):
        self.start('Керування оселями')
        context = self.workflows.context
        self.add('new', 'Додати оселю', lambda: self.new(context), style='btn-primary')
        records = self.workflows.list_household_management()
        if not records:
            self.content.append(label('Осель ще немає.'))
        for household in records:
            self.content = section(household.name, card=True)
            self.box.append(self.content)
            self.content.append(label('Архівна оселя' if household.archived else 'Активна оселя'))
            if household.address:
                self.content.append(label(household.address))
            if household.archived:
                self.add((household.household_id, 'restore'), 'Відновити', lambda row=household: self.restore(context, row))
            else:
                self.add((household.household_id, 'archive'), 'Архівувати', lambda row=household: self.archive(context, row))
            self.add((household.household_id, 'delete'), 'Видалити', lambda row=household: self.delete(context, row), style='btn-danger')

    def new(self, context):
        return add_household_editor(
            self.editor('Нова оселя'),
            lambda name, address: self.workflows.create_household(context, name, address.strip() or None),
        )

    def archive(self, context, household):
        editor = self.editor('Архівувати оселю')
        editor.box.append(label(f'«{household.name}» зникне з перемикача осель. Її записи збережуться.'))
        pending = None

        def navigate():
            if not editor.window.get_visible() or pending is None or self.open_final_period is None:
                return
            self.workflows.validate_archive_final_reading(context, pending)
            self.open_final_period(pending)
            editor.window.destroy()

        readings = editor.action('Відкрити показники', navigate, close=False)
        readings.set_visible(False)

        def submit():
            nonlocal pending
            if not editor.window.get_visible():
                return
            pending = None
            readings.set_visible(False)
            try:
                self.workflows.archive_household(context, household.household_id)
            except HouseholdArchiveError as error:
                if error.household_id == household.household_id and error.pending is not None and error.pending.actionable and error.pending.service_id:
                    pending = error.pending
                    readings.set_label(f'Відкрити показники за {pending.month}')
                    readings.set_visible(self.open_final_period is not None)
                destination = 'Відкрийте розділ «Лічильники» або введіть кінцеві показники.' if error.final_month else (
                    'Відкрийте розділ «Послуги» цієї оселі.'
                )
                raise ValueError(f'{error}. {destination}') from error

        editor.action('Архівувати', submit, style='btn-warning')
        return editor

    def restore(self, context, household):
        self.workflows.restore_household(context, household.household_id)
        self.changed()

    def delete(self, context, household):
        editor = self.editor('Видалити оселю')
        editor.box.append(label(f'Назавжди видалити «{household.name}»? Видалити можна лише оселю без пов’язаних записів.'))
        editor.action('Видалити', lambda: self.workflows.delete_household(context, household.household_id, confirmed=True), style='btn-danger')
        return editor
