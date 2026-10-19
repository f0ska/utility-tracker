# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from application.desktop_contract import (
    ExportForm,
    QuickReportScreen,
    SubmitExport,
)
from ui.widgets import create_string_dropdown


def _modal_box(spacing=12):
    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=spacing,
    )
    box.set_margin_start(20)
    box.set_margin_end(20)
    box.set_margin_top(20)
    box.set_margin_bottom(20)
    return box


class GtkQuickReport:
    """GTK projection of provider-specific values prepared for copying."""

    def __init__(
        self,
        screen: QuickReportScreen,
        on_copy: Callable[[str], bool | None],
    ):
        self._screen = screen
        self._on_copy = on_copy
        self._root = _modal_box(15)
        self._root.set_margin_start(20)
        self._root.set_margin_end(20)
        self._root.set_margin_top(20)
        self._root.set_margin_bottom(20)

        title = Gtk.Label(label=screen.title)
        title.add_css_class("dashboard-section-title")
        title.set_halign(Gtk.Align.START)
        self._root.append(title)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        self._root.append(scroll)

        cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        scroll.set_child(cards)

        for report_card in screen.cards:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            card.add_css_class("card")
            card_title = Gtk.Label(label=report_card.title)
            card_title.add_css_class("card-title")
            card_title.set_halign(Gtk.Align.START)
            card.append(card_title)
            cards.append(card)

            for item in report_card.items:
                self._append_item(card, item.label, item.text)

    @property
    def widget(self):
        return self._root

    def _append_item(self, card, label_text: str, display_text: str):
        item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        item.set_margin_bottom(6)

        if label_text:
            label = Gtk.Label(label=label_text)
            label.add_css_class("value-label")
            label.set_halign(Gtk.Align.START)
            item.append(label)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)
        item.append(row)

        value = Gtk.Label(label=display_text)
        value.set_hexpand(True)
        value.set_halign(Gtk.Align.START)
        value.set_selectable(True)
        row.append(value)

        copy = Gtk.Button(label=self._screen.copy_label)
        copy.add_css_class("btn-secondary")
        copy.set_valign(Gtk.Align.CENTER)
        copy.connect(
            "clicked",
            lambda button: self._copy(button, display_text),
        )
        row.append(copy)
        card.append(item)

    def _copy(self, button, text: str):
        if self._on_copy(text) is False:
            return
        button.set_label(self._screen.copied_label)
        GLib.timeout_add(
            1500,
            lambda: button.set_label(self._screen.copy_label) or False,
        )


class GtkExportForm:
    """GTK adapter for selecting the inclusive workbook period range."""

    def __init__(
        self,
        form: ExportForm,
        on_submit: Callable[[SubmitExport], None],
        on_cancel: Callable[[], None],
    ):
        periods = form.periods
        if not periods:
            raise ValueError("Export form has no periods")
        if len(periods) != len(set(periods)):
            raise ValueError("Export form has duplicate periods")
        if form.default_start not in periods or form.default_end not in periods:
            raise ValueError("Export form defaults are not available")
        if form.default_start > form.default_end:
            raise ValueError("Export form default range is reversed")

        self._form = form
        self._on_submit = on_submit
        self._root = _modal_box()

        prompt = Gtk.Label(label=form.prompt)
        prompt.set_halign(Gtk.Align.START)
        self._root.append(prompt)

        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(10)
        self._root.append(grid)

        start_label = Gtk.Label(label="Початковий місяць:")
        start_label.set_halign(Gtk.Align.START)
        grid.attach(start_label, 0, 0, 1, 1)
        self._start = create_string_dropdown(periods)
        self._start.set_selected(periods.index(form.default_start))
        grid.attach(self._start, 1, 0, 1, 1)

        end_label = Gtk.Label(label="Кінцевий місяць:")
        end_label.set_halign(Gtk.Align.START)
        grid.attach(end_label, 0, 1, 1, 1)
        self._end = create_string_dropdown(periods)
        self._end.set_selected(periods.index(form.default_end))
        grid.attach(self._end, 1, 1, 1, 1)

        format_label = Gtk.Label(label=form.format_text)
        format_label.set_halign(Gtk.Align.START)
        format_label.add_css_class("value-label")
        self._root.append(format_label)

        buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        buttons.set_halign(Gtk.Align.START)
        buttons.set_margin_top(16)
        export = Gtk.Button(label=form.export_label)
        export.add_css_class("btn-primary")
        export.connect("clicked", self._submit)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class("btn-secondary")
        cancel.connect("clicked", lambda _button: on_cancel())
        buttons.append(export)
        buttons.append(cancel)
        self._root.append(buttons)

    @property
    def widget(self):
        return self._root

    def _submit(self, _button):
        start = self._start.get_selected_item()
        end = self._end.get_selected_item()
        if start is None or end is None:
            raise ValueError("Export period selection is empty")
        self._on_submit(self._form.submission(
            start.get_string(),
            end.get_string(),
        ))
