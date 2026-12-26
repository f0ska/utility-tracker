"""Pages and forms of the household screens that are not shared yet."""
from collections.abc import Callable, Hashable
from typing import Any

from gi.repository import Gtk

from application.desktop.contract import ValidationError
from application.desktop.interfaces import DesktopWorkflows
from gtk_ui.controls import button, label
from gtk_ui.form_style import (
    actions,
    card_header,
    details_table,
    show_error,
)
from gtk_ui.views import GtkEditor, GtkFormArea, GtkPage


def details_section(container, title, headers, rows, empty_message, *, expanding_columns=()):
    container.append(card_header(title))
    if rows:
        container.append(details_table(headers, rows, expanding_columns=expanding_columns))
    else:
        container.append(label(empty_message))


class HouseholdEditor(GtkEditor):
    """A form whose workflow errors name the field that gets the focus."""

    def __init__(self, *args: Any, **options: Any):
        super().__init__(*args, **options)
        self.field_controls: dict[str, Any] = {}

    def entry(
        self, key: Hashable, caption: str, initial: object = '', *,
        group: Any = None, field_key: str | None = None, **options: Any,
    ) -> Any:
        if group is not None:
            options['area'] = GtkFormArea(group)
        entry = super().entry(key, caption, initial, **options)
        if field_key is not None:
            self.field_controls[field_key] = entry
        return entry

    def choice(self, key, caption, items, selected=None, *, group=None, area=None):
        return super().choice(key, caption, items, selected, area=area if group is None else GtkFormArea(group))

    def report(self, error: Exception) -> None:
        if not isinstance(error, ValidationError):
            super().report(error)
            return
        problem = next((problem for problem in error.fields if problem.field in self.field_controls), None)
        message = str(error)
        if problem is not None and problem.field in ('payment.custom_amount', 'balance_adjustment.amount'):
            message = problem.message
        show_error(self.error, message, focus=self.field_controls[problem.field] if problem is not None else None)


class HouseholdPage(GtkPage):
    def __init__(self, workflows: DesktopWorkflows, on_success: Callable[[], None]):
        super().__init__()
        self.workflows = workflows
        self.on_success = on_success

    def editor(self, title, *, dismiss=None):
        return self._own(HouseholdEditor(title, self.changed, dismiss=dismiss))

    def changed(self):
        self.refresh()
        self.on_success()

    def add(self, key, caption, callback, *, role='secondary', menu=None):
        if menu is not None:
            self.controls[key] = menu.add_action(
                caption, lambda: self.invoke(callback), destructive=role == 'danger',
            )
            return
        container = self.content
        if container not in self._action_areas:
            area = actions()
            if isinstance(container, Gtk.Box):
                area.set_margin_top(0)
            container.append(area)
            self._action_areas[container] = area
        self.controls[key] = button(
            self._action_areas[container], caption, lambda: self.invoke(callback), f'btn-{role}',
        )

    def start(self, title, *, parent_title=None):
        super().start(title, parent_title=parent_title)
        self._action_areas = {self.content: self._commands}

    def refresh(self):
        raise NotImplementedError
