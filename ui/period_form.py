# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import PeriodForm, PeriodFormMode, SubmitPeriod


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

        self._root = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
        )
        self._root.set_margin_top(20)
        self._root.set_margin_bottom(20)
        self._root.set_margin_start(20)
        self._root.set_margin_end(20)

        period_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
        )
        period_row.append(Gtk.Label(label="Період (РРРР-ММ):"))
        self._period_entry = Gtk.Entry()
        self._period_entry.set_text(form.period)
        self._period_entry.set_sensitive(False)
        period_row.append(self._period_entry)
        self._root.append(period_row)

        for group in form.groups:
            heading = Gtk.Label(label=group.title)
            heading.set_halign(Gtk.Align.START)
            heading.add_css_class("heading")
            self._root.append(heading)
            if group.reading_status:
                message = Gtk.Label(label=group.reading_status, wrap=True, xalign=0)
                self._root.append(message)
            for field in group.fields:
                self._append_field(field)

        buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        buttons.set_halign(Gtk.Align.START)
        buttons.set_margin_top(16)
        save = Gtk.Button(label="Зберегти")
        self._save = save
        if form.context is not None and form.context.workspace_kind == "household":
            save.set_sensitive(form.mode is PeriodFormMode.CREATE)
        save.add_css_class("btn-primary")
        save.connect("clicked", self._submit)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        cancel.connect(
            "clicked",
            lambda _button: self._on_cancel(),
        )
        buttons.append(save)
        buttons.append(cancel)
        self._root.append(buttons)

    @property
    def widget(self):
        return self._root

    def mark_stale(self):
        self._save.set_sensitive(False)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        return bool(entry.grab_focus())

    def _append_field(self, field):
        row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
        )
        unit = f" ({field.unit})" if field.unit else ""
        label = Gtk.Label(label=f"{field.label}{unit}:")
        label.set_size_request(230, -1)
        label.set_halign(Gtk.Align.START)

        entry = Gtk.Entry()
        entry.set_sensitive(field.editable)
        if field.lock_reason:
            entry.set_tooltip_text(field.lock_reason)
        if field.initial is not None:
            entry.set_text(str(field.initial))

        row.append(label)
        row.append(entry)
        self._root.append(row)
        self._entries[field.key] = entry

    def _submit(self, _button):
        self._on_submit(self._form.submission({
            key: entry.get_text()
            for key, entry in self._entries.items()
        }))
