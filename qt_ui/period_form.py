from collections.abc import Callable

from PySide6.QtWidgets import QLineEdit

from application.desktop.contract import PeriodForm, SubmitPeriod
from presentation.entry_forms import (
    CANCEL_CAPTION,
    PERIOD_CAPTION,
    PERIOD_TITLE,
    SAVE_CAPTION,
    SwitchAction,
    field_caption,
    period_can_be_saved,
    shown_lock_hints,
    validate_period_form,
)
from qt_ui.form_style import FormPage, action_button, entry_row, focus_entry


class QtPeriodForm(FormPage):
    """Qt adapter for create/amend period inputs inside a modal."""

    def __init__(
        self,
        form: PeriodForm,
        on_submit: Callable[[SubmitPeriod], None],
        on_cancel: Callable[[], None],
        *,
        switch_action: SwitchAction | None = None,
    ):
        validate_period_form(form)
        super().__init__(PERIOD_TITLE)
        self._form = form
        self._on_submit = on_submit
        self._entries: dict[str, QLineEdit] = {}
        entry_row(self.add_section(), PERIOD_CAPTION, form.period, editable=False).setObjectName("period")
        if hint := form.unavailable_reason or form.entry_hint:
            self.add_section(description=hint)
        lock_hints = shown_lock_hints(form)
        for group in form.groups:
            section = self.add_section(group.title, group.reading_status)
            for field in group.fields:
                entry = entry_row(
                    section, f"{field_caption(field)}:", field.initial,
                    editable=field.editable, lock_reason=field.lock_reason, show_hint=field.key in lock_hints,
                )
                entry.setObjectName(field.key)
                self._entries[field.key] = entry

        commands = [action_button(CANCEL_CAPTION, on_cancel)]
        if switch_action is not None:
            commands.insert(0, action_button(*switch_action))
        self._save = action_button(SAVE_CAPTION, self._submit, "primary")
        self._save.setObjectName("period-submit")
        self._save.setEnabled(period_can_be_saved(form))
        self.add_actions([*commands, self._save])

    def mark_stale(self) -> None:
        self._save.setEnabled(False)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        return entry is not None and focus_entry(entry)

    def _submit(self) -> None:
        self._on_submit(self._form.submission({
            key: entry.text() for key, entry in self._entries.items() if entry.isEnabled()
        }))
