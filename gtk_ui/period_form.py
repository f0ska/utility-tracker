# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")

from application.desktop.contract import PeriodForm, PeriodFormMode, SubmitPeriod
from gtk_ui.form_style import FormPage, action_button, entry_row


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

        keys = [
            field.key
            for group in form.groups
            for field in group.fields
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Period form contains duplicate field keys")
        if any(
            group.can_edit != any(field.editable for field in group.fields)
            and not (form.context is not None and form.context.household_id is not None and not group.fields)
            for group in form.groups
        ):
            raise ValueError("Period form contains inconsistent group editability")

        self._page = FormPage('Показники за період', modal=True)
        self._root = self._page.body
        period_group = self._page.add_section()
        self._period_entry = entry_row(period_group, 'Період (РРРР-ММ):', form.period, editable=False)
        if form.unavailable_reason:
            self._page.add_section(description=form.unavailable_reason)
        for group in form.groups:
            self._group = self._page.add_section(group.title, group.reading_status or None)
            self._visible_hints = {group.reading_status} if group.reading_status else set()
            for field in group.fields:
                self._append_field(field)

        buttons = self._page.add_actions()
        if switch_action is not None:
            caption, switch = switch_action
            other_readings = action_button(caption)
            other_readings.connect("clicked", lambda _button: switch())
            buttons.append(other_readings)
        cancel = action_button("Скасувати")
        cancel.connect("clicked", lambda _button: self._on_cancel())
        buttons.append(cancel)
        self._save = action_button("Зберегти", "btn-primary")
        if form.context is not None and form.context.household_id is not None:
            self._save.set_sensitive(
                form.mode is PeriodFormMode.CREATE or any(group.can_edit for group in form.groups)
            )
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

    def _append_field(self, field):
        unit = f" ({field.unit})" if field.unit else ""
        self._entries[field.key] = entry_row(
            self._group, f"{field.label}{unit}:", field.initial,
            editable=field.editable, lock_reason=field.lock_reason,
            show_hint=field.lock_reason not in self._visible_hints,
        )

        if field.lock_reason:
            self._visible_hints.add(field.lock_reason)

    def _submit(self, _button):
        self._on_submit(self._form.submission({
            key: entry.get_text()
            for key, entry in self._entries.items()
        }))
