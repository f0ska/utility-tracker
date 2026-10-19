# pyright: reportMissingImports=false

from typing import Protocol, cast

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from application.desktop_contract import (
    DesktopWorkflowError,
    LegacySubmitTariffs,
    QuantityDefaultsForm,
    SubmitQuantityDefaults,
    SubmitTariffs,
    TariffForm,
)
from core.tariff_dates import normalize_effective_date


class TariffReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def tariff_form(self, effective_date: str | None = None, account_key: str | None = None) -> TariffForm: ...

    def quantity_defaults_form(self) -> QuantityDefaultsForm: ...


class TariffCallbacks(Protocol):
    def submit_tariff_form(self, command: SubmitTariffs | LegacySubmitTariffs) -> None: ...

    def submit_quantity_defaults_form(self, command: SubmitQuantityDefaults) -> None: ...

    def report_tariff_error(self, error: DesktopWorkflowError) -> None: ...


class GtkTariffs:
    """GTK adapter for the tariff settings form."""

    def __init__(
        self,
        workflows: TariffReader,
        callbacks: TariffCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks
        self._entries = {}
        self._form = None

        self._root = Gtk.ScrolledWindow()
        self._root.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self._box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=15,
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
            if not hasattr(self, 'household'):
                self.household = GtkHouseholdTariffs(cast(DesktopWorkflows, self._workflows), self.refresh)
            self._clear_container(self._box)
            if self.household.widget.get_parent() is not None:
                self.household.widget.unparent()
            self._box.append(self.household.widget)
            self.household.refresh()
            return
        form = self._workflows.tariff_form()
        self._render(form)

    def refresh_editor(self, account_key, effective_date):
        self._render(
            self._workflows.tariff_form(effective_date, account_key), account_key,
        )

    def _render(self, form, editor=None):
        keys = [field.key for field in form.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Tariff form contains duplicate field keys")

        self._clear_container(self._box)
        self._form = form
        self._editor = editor
        self._entries = {}

        title = Gtk.Label(label="Налаштування тарифів")
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        self._box.append(title)

        if isinstance(form, TariffForm) and form.groups and editor is None:
            grid = Gtk.Grid()
            grid.set_row_spacing(18)
            grid.set_column_spacing(18)
            grid.set_column_homogeneous(True)
            self._box.append(grid)
            for index, group in enumerate(form.groups):
                group_box = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=8,
                )
                group_box.add_css_class("settings-section")
                group_box.set_hexpand(True)
                group_box.set_halign(Gtk.Align.FILL)
                section = Gtk.Label(label=group.title)
                section.set_halign(Gtk.Align.START)
                section.add_css_class("settings-section-title")
                group_box.append(section)
                for field in group.fields:
                    value = Gtk.Label(label=f"{field.label}: {field.initial}")
                    value.set_halign(Gtk.Align.START)
                    value.add_css_class("value-label")
                    group_box.append(value)
                edit = Gtk.Button(label="Змінити")
                edit.add_css_class("btn-secondary")
                edit.set_halign(Gtk.Align.START)
                edit.connect("clicked", self._open_group, group.account_key)
                group_box.append(edit)
                grid.attach(group_box, index % 2, index // 2, 1, 1)
            if form.quantity_defaults:
                index = len(form.groups)
                group_box = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL,
                    spacing=8,
                )
                group_box.add_css_class("settings-section")
                group_box.set_hexpand(True)
                group_box.set_halign(Gtk.Align.FILL)
                section = Gtk.Label(label="Типові обсяги")
                section.set_halign(Gtk.Align.START)
                section.add_css_class("settings-section-title")
                group_box.append(section)
                for field in form.quantity_defaults:
                    value = Gtk.Label(label=f"{field.label}: {field.initial}")
                    value.set_halign(Gtk.Align.START)
                    value.add_css_class("value-label")
                    group_box.append(value)
                defaults = Gtk.Button(label="Змінити обсяг")
                defaults.add_css_class("btn-secondary")
                defaults.set_halign(Gtk.Align.START)
                defaults.connect("clicked", self._open_quantity_defaults)
                group_box.append(defaults)
                grid.attach(group_box, index % 2, index // 2, 1, 1)
            return

        if isinstance(form, TariffForm):
            date_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            date_label = Gtk.Label(label="Дата дії тарифу:")
            date_label.set_halign(Gtk.Align.START)
            date_label.set_wrap(True)
            date_label.set_size_request(180, -1)
            date_row.append(date_label)
            self._effective_date = Gtk.Entry()
            self._effective_date.set_name("tariff-effective-date")
            self._effective_date.set_text(normalize_effective_date(form.effective_date))
            self._effective_date.connect("activate", self._reload_effective_date)
            date_row.append(self._effective_date)
            self._box.append(date_row)

        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(18)
        grid.set_column_homogeneous(True)
        grid.set_size_request(720, -1)
        grid.set_halign(Gtk.Align.START)
        self._box.append(grid)

        for index, field in enumerate(form.fields):
            label_text = field.label
            if field.unit:
                label_text += f" ({field.unit})"
            label = Gtk.Label(label=f"{label_text}:")
            label.set_halign(Gtk.Align.START)
            label.set_wrap(True)
            label.set_size_request(180, -1)
            grid.attach(label, 0, index, 1, 1)

            entry = Gtk.Entry()
            entry.set_size_request(220, -1)
            entry.set_text(
                "" if field.initial is None else str(field.initial)
            )
            entry.set_sensitive(field.editable)
            if field.lock_reason:
                entry.set_tooltip_text(field.lock_reason)
            grid.attach(entry, 1, index, 1, 1)
            self._entries[field.key] = entry

        save = Gtk.Button(label=("Зберегти обсяг" if isinstance(form, QuantityDefaultsForm)
                                 else "Зберегти тарифи"))
        save.add_css_class("btn-primary")
        save.set_halign(Gtk.Align.START)
        save.connect("clicked", self._submit)
        self._box.append(save)

    def _open_group(self, _button, account_key):
        self._render(self._workflows.tariff_form(account_key=account_key), account_key)

    def _open_quantity_defaults(self, _button):
        self._render(self._workflows.quantity_defaults_form(), "quantity_defaults")

    def _reload_effective_date(self, _entry):
        try:
            self._render(self._workflows.tariff_form(
                effective_date=self._effective_date.get_text(), account_key=self._editor,
            ), self._editor)
        except DesktopWorkflowError as error:
            self._effective_date.grab_focus()
            reporter = getattr(self._callbacks, "report_tariff_error", None)
            if reporter is not None:
                reporter(error)

    def focus_field(self, key: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        return bool(entry.grab_focus())

    def _submit(self, _button):
        if self._form is None:
            raise RuntimeError("Tariff form has not been loaded")
        if isinstance(self._form, TariffForm) and (
            self._effective_date.get_text() != normalize_effective_date(self._form.effective_date)
        ):
            self._reload_effective_date(self._effective_date)
            return
        values = {
            key: entry.get_text()
            for key, entry in self._entries.items()
        }
        if isinstance(self._form, QuantityDefaultsForm):
            self._callbacks.submit_quantity_defaults_form(self._form.submission(values))
        else:
            self._callbacks.submit_tariff_form(self._form.submission(values))

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
