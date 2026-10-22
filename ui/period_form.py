# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import PeriodForm, PeriodFormMode, SubmitPeriod
from ui.form_style import FormPage, entry_row


class GtkPeriodForm:
    """GTK adapter for create/amend period inputs inside a modal."""

    def __init__(
        self,
        form: PeriodForm,
        on_submit: Callable[[SubmitPeriod], None],
        on_cancel: Callable[[], None],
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
            and not (form.context is not None and form.context.workspace_kind == "household" and not group.fields)
            for group in form.groups
        ):
            raise ValueError("Period form contains inconsistent group editability")

        self._page = FormPage('Показники за період', modal=True)
        self._root = self._page.body
        period_group = self._page.add_section()
        self._period_entry = entry_row(period_group, 'Період (РРРР-ММ):', form.period, editable=False)
        for group in form.groups:
            self._group = self._page.add_section(group.title, group.reading_status or None)
            self._visible_hints = {group.reading_status} if group.reading_status else set()
            for field in group.fields:
                self._append_field(field)

        buttons = self._page.add_actions()
        save = Gtk.Button(label="Зберегти")
        self._save = save
        if form.context is not None and form.context.workspace_kind == "household":
            save.set_sensitive(form.mode is PeriodFormMode.CREATE)
        save.add_css_class("btn-primary")
        save.add_css_class("form-native-action")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._submit)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        cancel.add_css_class("form-native-action")
        cancel.connect(
            "clicked",
            lambda _button: self._on_cancel(),
        )
        cancel.set_halign(Gtk.Align.END)
        buttons.append(cancel)
        save.set_halign(Gtk.Align.END)
        buttons.append(save)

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
