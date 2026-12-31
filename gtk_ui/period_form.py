# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")

from application.desktop.contract import PeriodForm, SubmitPeriod
from gtk_ui.form_style import FormPage, action_button, entry_row
from presentation.entry_forms import (
    CANCEL_CAPTION,
    PERIOD_CAPTION,
    PERIOD_TITLE,
    SAVE_CAPTION,
    field_caption,
    period_can_be_saved,
    shown_lock_hints,
    validate_period_form,
)


class GtkPeriodForm:
    """GTK adapter for create/amend period inputs inside a modal."""

    def __init__(
        self,
        form: PeriodForm,
        on_submit: Callable[[SubmitPeriod], None],
        on_cancel: Callable[[], None],
        *,
        switch_action: tuple[str, Callable[[], None]] | None = None,
    ):
        self._form = form
        self._on_submit = on_submit
        self._on_cancel = on_cancel
        self._entries = {}

        validate_period_form(form)
        lock_hints = shown_lock_hints(form)
        self._page = FormPage(PERIOD_TITLE, modal=True)
        self._root = self._page.body
        period_group = self._page.add_section()
        entry_row(period_group, PERIOD_CAPTION, form.period, editable=False)
        if hint := form.unavailable_reason or form.entry_hint:
            self._page.add_section(description=hint)
        for group in form.groups:
            self._group = self._page.add_section(group.title, group.reading_status or None)
            for field in group.fields:
                self._append_field(field, show_hint=field.key in lock_hints)

        buttons = self._page.add_actions()
        if switch_action is not None:
            caption, switch = switch_action
            other_readings = action_button(caption)
            other_readings.connect("clicked", lambda _button: switch())
            buttons.append(other_readings)
        cancel = action_button(CANCEL_CAPTION)
        cancel.connect("clicked", lambda _button: self._on_cancel())
        buttons.append(cancel)
        self._save = action_button(SAVE_CAPTION, "btn-primary")
        self._save.set_sensitive(period_can_be_saved(form))
        self._save.connect("clicked", self._submit)
        buttons.append(self._save)

    @property
    def widget(self):
        return self._page.widget

    def mark_stale(self):
        self._save.set_sensitive(False)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        return bool(entry.grab_focus())

    def _append_field(self, field, *, show_hint):
        self._entries[field.key] = entry_row(
            self._group, f"{field_caption(field)}:", field.initial,
            editable=field.editable, lock_reason=field.lock_reason, show_hint=show_hint,
        )

    def _submit(self, _button):
        self._on_submit(self._form.submission({
            key: entry.get_text()
            for key, entry in self._entries.items() if entry.get_sensitive()
        }))
