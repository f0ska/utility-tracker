# pyright: reportMissingImports=false

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from application.desktop.contract import (
    ExportForm,
    QuickReportScreen,
    SubmitExport,
)
from gtk_ui.controls import create_string_dropdown
from gtk_ui.form_style import (
    FormPage,
    action_button,
    card_header,
    choice_row,
    content_card,
    heading_row,
)
from presentation.entry_forms import (
    CANCEL_CAPTION,
    EXPORT_END_CAPTION,
    EXPORT_START_CAPTION,
    EXPORT_TITLE,
    REPORT_COPY_FEEDBACK_MS,
    validate_export_form,
)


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
        self._first_copy: Gtk.Button | None = None

        title = Gtk.Label(label=screen.title, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        title.add_css_class("dashboard-section-title")
        title.set_halign(Gtk.Align.START)
        self._root.append(heading_row(title))

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        self._root.append(scroll)

        cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
        scroll.set_child(cards)

        for report_card in screen.cards:
            card = content_card(spacing=10)
            card.append(card_header(report_card.title))
            cards.append(card)

            for item in report_card.items:
                self._append_item(card, item.label, item.text)
        self._root.connect("notify::root", self._focus_first_copy)

    @property
    def widget(self):
        return self._root

    def _focus_first_copy(self, *_args):
        # Otherwise the window gives the focus to the first value and selects its text.
        window = self._root.get_root()
        if window is not None and self._first_copy is not None:
            window.set_focus(self._first_copy)

    def _append_item(self, card, label_text: str, display_text: str):
        item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        item.set_margin_bottom(6)

        if label_text:
            label = Gtk.Label(label=label_text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
            label.add_css_class("value-label")
            label.set_halign(Gtk.Align.START)
            item.append(label)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)
        item.append(row)

        value = Gtk.Label(label=display_text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        value.set_hexpand(True)
        # Any other alignment would make GTK break the value to the height of the button.
        value.set_halign(Gtk.Align.FILL)
        value.set_xalign(0)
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
        if self._first_copy is None:
            self._first_copy = copy
        card.append(item)

    def _copy(self, button, text: str):
        if self._on_copy(text) is False:
            return
        button.set_label(self._screen.copied_label)
        GLib.timeout_add(
            REPORT_COPY_FEEDBACK_MS,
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
        validate_export_form(form)
        periods = form.periods

        self._form = form
        self._on_submit = on_submit
        self._page = FormPage(EXPORT_TITLE, form.prompt, modal=True)
        self._root = self._page.body
        group = self._page.add_section()
        self._start = create_string_dropdown(periods)
        self._start.set_selected(periods.index(form.default_start))
        choice_row(group, EXPORT_START_CAPTION, self._start)
        self._end = create_string_dropdown(periods)
        self._end.set_selected(periods.index(form.default_end))
        choice_row(group, EXPORT_END_CAPTION, self._end)

        format_label = Gtk.Label(label=form.format_text)
        format_label.set_halign(Gtk.Align.START)
        format_label.add_css_class("value-label")
        self._root.append(format_label)

        buttons = self._page.add_actions()
        cancel = action_button(CANCEL_CAPTION)
        cancel.connect("clicked", lambda _button: on_cancel())
        buttons.append(cancel)
        export = action_button(form.export_label, "btn-primary")
        export.connect("clicked", self._submit)
        buttons.append(export)

    @property
    def widget(self):
        return self._page.widget

    def _submit(self, _button):
        start = self._start.get_selected_item()
        end = self._end.get_selected_item()
        if start is None or end is None:
            raise ValueError("Export period selection is empty")
        self._on_submit(self._form.submission(
            start.get_string(),
            end.get_string(),
        ))
