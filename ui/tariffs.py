# pyright: reportMissingImports=false

from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from application.desktop_contract import (
    DesktopWorkflowError,
    LegacySubmitTariffs,
    QuantityDefaultsForm,
    SubmitQuantityDefaults,
    SubmitTariffs,
    TariffForm,
)
from core.tariff_dates import normalize_effective_date
from ui.dialogs import ModalWindow
from ui.form_style import FormPage, actions, content_card, entry_row, heading_row


class TariffReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def tariff_form(self, effective_date: str | None = None, account_key: str | None = None) -> TariffForm: ...

    def quantity_defaults_form(self) -> QuantityDefaultsForm: ...


class TariffCallbacks(Protocol):
    def submit_tariff_form(self, command: SubmitTariffs | LegacySubmitTariffs) -> None: ...

    def submit_quantity_defaults_form(self, command: SubmitQuantityDefaults) -> None: ...

    def report_tariff_error(self, error: DesktopWorkflowError) -> None: ...


@dataclass
class _TariffEditor:
    window: Any
    page: FormPage
    form: TariffForm | QuantityDefaultsForm
    account_key: str | None
    entries: dict[str, Any] = field(default_factory=dict)
    effective_date: Any = None
    live: bool = True


class GtkTariffs:
    """GTK adapter for the tariff settings form."""

    def __init__(
        self,
        workflows: TariffReader,
        callbacks: TariffCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self.active_editor: _TariffEditor | None = None

        self._root = Gtk.ScrolledWindow()
        self._root.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self._box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=24,
        )
        self._box.add_css_class("dashboard-container")
        self._root.set_child(self._box)

    @property
    def widget(self):
        return self._root

    def refresh(self):
        from application.desktop_interfaces import DesktopWorkflows
        from ui.households import GtkHouseholdTariffs, household_mode
        if household_mode(self._workflows):
            self._box.remove_css_class('dashboard-container')
            if not hasattr(self, 'household'):
                self.household = GtkHouseholdTariffs(cast(DesktopWorkflows, self._workflows), self.refresh)
            self._clear_container(self._box)
            self.household.widget.set_child(None)
            self._box.append(self.household.box)
            self.household.refresh()
            return
        self._box.add_css_class('dashboard-container')
        form = self._workflows.tariff_form()
        self._render(form)

    def refresh_editor(self, account_key, effective_date):
        editor = self.active_editor
        if editor is None or not editor.live or not isinstance(editor.form, TariffForm):
            return
        if editor.account_key == account_key:
            form = self._workflows.tariff_form(effective_date, account_key)
            self._validate(form)
            self._render_editor(editor, form)

    @staticmethod
    def _validate(form):
        keys = [item.key for item in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Tariff form contains duplicate field keys")

    def _render(self, form):
        self._validate(form)
        self._clear_container(self._box)

        title = Gtk.Label(label="Налаштування тарифів")
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self._box.append(heading_row(title))

        if isinstance(form, TariffForm) and form.groups:
            grid = Gtk.Grid()
            grid.set_row_spacing(24)
            grid.set_column_spacing(24)
            grid.set_column_homogeneous(True)
            self._box.append(grid)
            for index, group in enumerate(form.groups):
                group_box = content_card()
                group_box.set_hexpand(True)
                group_box.set_halign(Gtk.Align.FILL)
                section = Gtk.Label(label=group.title)
                section.set_wrap(True)
                section.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                section.set_width_chars(1)
                section.set_halign(Gtk.Align.START)
                section.add_css_class("settings-section-title")
                group_box.append(section)
                for field in group.fields:
                    value = Gtk.Label(label=f"{field.label}: {field.initial}")
                    value.set_wrap(True)
                    value.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    value.set_width_chars(1)
                    value.set_halign(Gtk.Align.START)
                    value.add_css_class("value-label")
                    group_box.append(value)
                edit = Gtk.Button(label="Змінити")
                edit.add_css_class("btn-secondary")
                edit.add_css_class("form-native-action")
                edit.set_halign(Gtk.Align.END)
                edit.connect("clicked", self._open_group, group.account_key)
                footer = actions()
                footer.set_margin_top(0)
                footer.append(edit)
                group_box.append(footer)
                grid.attach(group_box, index % 2, index // 2, 1, 1)
            if form.quantity_defaults:
                index = len(form.groups)
                group_box = content_card()
                group_box.set_hexpand(True)
                group_box.set_halign(Gtk.Align.FILL)
                section = Gtk.Label(label="Типові обсяги")
                section.set_wrap(True)
                section.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                section.set_width_chars(1)
                section.set_halign(Gtk.Align.START)
                section.add_css_class("settings-section-title")
                group_box.append(section)
                for field in form.quantity_defaults:
                    value = Gtk.Label(label=f"{field.label}: {field.initial}")
                    value.set_wrap(True)
                    value.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    value.set_width_chars(1)
                    value.set_halign(Gtk.Align.START)
                    value.add_css_class("value-label")
                    group_box.append(value)
                defaults = Gtk.Button(label="Змінити обсяг")
                defaults.add_css_class("btn-secondary")
                defaults.add_css_class("form-native-action")
                defaults.set_halign(Gtk.Align.END)
                defaults.connect("clicked", self._open_quantity_defaults)
                footer = actions()
                footer.set_margin_top(0)
                footer.append(defaults)
                group_box.append(footer)
                grid.attach(group_box, index % 2, index // 2, 1, 1)
            return

        summary = content_card()
        for item in form.fields:
            label = Gtk.Label(label=f"{item.label}: {item.initial}")
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_width_chars(1)
            label.set_halign(Gtk.Align.START)
            summary.append(label)
        edit = Gtk.Button(label="Змінити")
        edit.add_css_class("btn-secondary")
        edit.add_css_class("form-native-action")
        edit.set_halign(Gtk.Align.END)
        edit.connect("clicked", self._open_group, None)
        footer = actions()
        footer.set_margin_top(0)
        footer.append(edit)
        summary.append(footer)
        self._box.append(summary)

    def _open_editor(self, form, account_key):
        self._validate(form)
        root = self.widget.get_root()
        window = ModalWindow("Типові обсяги" if isinstance(form, QuantityDefaultsForm) else "Тарифи",
                             transient_for=root if isinstance(root, Gtk.Window) else None)
        window.set_default_size(450, -1)
        editor = _TariffEditor(window, FormPage("", modal=True), form, account_key)
        self.active_editor = editor

        parent_handler = root.connect("unrealize", lambda _parent: window.destroy()) if isinstance(root, Gtk.Window) else None

        def closed(_window):
            if not editor.live:
                return
            editor.live = False
            if parent_handler is not None:
                root.disconnect(parent_handler)
            if self.active_editor is editor:
                self.active_editor = None

        window.connect("hide", closed)
        window.connect("unrealize", closed)
        self._render_editor(editor, form)
        window.present()

    def _render_editor(self, editor, form):
        self._validate(form)
        page = FormPage("Типові обсяги" if isinstance(form, QuantityDefaultsForm) else "Тарифи", modal=True)
        fields = page.add_section()
        entries = {}
        date = None
        if isinstance(form, TariffForm):
            date = entry_row(fields, "Дата дії тарифу", normalize_effective_date(form.effective_date))
            date.set_name("tariff-effective-date")
            date.connect("activate", self._reload_effective_date, editor)
        for item in form.fields:
            unit = f" ({item.unit})" if item.unit else ""
            entries[item.key] = entry_row(fields, f"{item.label}{unit}:", item.initial,
                                          editable=item.editable, lock_reason=item.lock_reason)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        cancel.add_css_class("form-native-action")
        cancel.set_halign(Gtk.Align.END)
        cancel.connect("clicked", lambda _button: self.complete_editor(editor))
        save = Gtk.Button(label="Зберегти обсяг" if isinstance(form, QuantityDefaultsForm) else "Зберегти тарифи")
        save.add_css_class("btn-primary")
        save.add_css_class("form-native-action")
        save.add_css_class("suggested-action")
        save.set_halign(Gtk.Align.END)
        save.connect("clicked", self._submit, editor)
        actions = page.add_actions()
        actions.append(cancel)
        actions.append(save)
        editor.form, editor.page = form, page
        editor.entries, editor.effective_date = entries, date
        editor.window.set_child(page.widget)

    def _present_existing(self):
        if self.active_editor is not None and self.active_editor.live:
            self.active_editor.window.present()
            return True
        return False

    def _open_group(self, _button, account_key):
        if self._present_existing():
            return
        self._open_editor(self._workflows.tariff_form(account_key=account_key), account_key)

    def _open_quantity_defaults(self, _button):
        if self._present_existing():
            return
        self._open_editor(self._workflows.quantity_defaults_form(), None)

    def complete_editor(self, editor):
        if editor is not None and editor is self.active_editor and editor.live:
            editor.window.destroy()

    def _reload_effective_date(self, _entry, editor):
        if editor is not self.active_editor or not editor.live or not isinstance(editor.form, TariffForm):
            return
        try:
            form = self._workflows.tariff_form(
                effective_date=editor.effective_date.get_text(), account_key=editor.account_key,
            )
            self._validate(form)
            self._render_editor(editor, form)
        except DesktopWorkflowError as error:
            editor.effective_date.grab_focus()
            self._callbacks.report_tariff_error(error)

    def focus_field(self, key: str) -> bool:
        editor = self.active_editor
        if editor is None or not editor.live:
            return False
        entry = editor.entries.get(key)
        if entry is None or not entry.get_sensitive():
            return False
        return bool(entry.grab_focus())

    def _submit(self, _button, editor):
        if editor is not self.active_editor or not editor.live:
            return
        form = editor.form
        if isinstance(form, TariffForm) and (
            editor.effective_date.get_text() != normalize_effective_date(form.effective_date)
        ):
            self._reload_effective_date(editor.effective_date, editor)
            return
        values = {key: entry.get_text() for key, entry in editor.entries.items()}
        if isinstance(form, QuantityDefaultsForm):
            self._callbacks.submit_quantity_defaults_form(form.submission(values))
        else:
            self._callbacks.submit_tariff_form(form.submission(values))

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
