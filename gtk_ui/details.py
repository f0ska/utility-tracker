# pyright: reportMissingImports=false

from typing import Protocol

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from application.desktop.contract import DetailsScreen, RowRole
from gtk_ui.form_style import actions, heading_row


class DetailsCallbacks(Protocol):
    def close_details(self) -> None: ...


class GtkDetails:
    """GTK adapter for normalized period details."""

    def __init__(self, callbacks: DetailsCallbacks):
        self._callbacks = callbacks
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

    def show(self, screen: DetailsScreen, *, parent_title: str | None = None):
        content = self._build_content(screen, parent_title)
        self._clear_container(self._box)
        viewport = self._root.get_child()
        if isinstance(viewport, Gtk.Viewport):
            viewport.set_scroll_to_focus(True)
        for child in content:
            self._box.append(child)

    def _build_content(self, screen, parent_title):
        back = Gtk.Button(label=screen.back_label)
        back.add_css_class("btn-secondary")
        back.connect(
            "clicked",
            lambda _button: self._callbacks.close_details(),
        )
        commands = actions()
        commands.set_margin_top(0)
        commands.append(back)

        title = Gtk.Label(label=screen.title)
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("dashboard-section-title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        header = heading_row(title, commands, parent_title=parent_title)
        header.add_css_class("details-header-box")

        notebook = Gtk.Notebook()
        notebook.add_css_class("details-notebook")
        notebook.set_scrollable(True)
        focus = Gtk.EventControllerFocus()

        def notebook_focus_changed(controller, _param):
            # Only the notebook itself must avoid revealing its full tall extent.
            # Resolve the current viewport synchronously; no old view is retained.
            viewport = notebook.get_parent()
            while viewport is not None and not isinstance(viewport, Gtk.Viewport):
                viewport = viewport.get_parent()
            if viewport is not None:
                viewport.set_scroll_to_focus(not controller.is_focus())

        focus.connect('notify::is-focus', notebook_focus_changed)
        notebook.add_controller(focus)
        notebook.append_page(
            self._summary_tab(screen),
            Gtk.Label(label="Зведена"),
        )
        for utility in screen.utilities:
            notebook.append_page(
                self._utility_tab(utility),
                Gtk.Label(label=utility.title),
            )
        return header, notebook

    def _summary_tab(self, screen):
        summary = self._tab_box()
        title = Gtk.Label(label="Зведена таблиця рахунків")
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("details-tab-title")
        title.set_halign(Gtk.Align.START)
        summary.append(title)
        self._append_table(summary, screen.summary)

        settlements_title = Gtk.Label(label="Оплати та баланс")
        settlements_title.set_wrap(True)
        settlements_title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        settlements_title.set_width_chars(1)
        settlements_title.add_css_class("details-tab-title")
        settlements_title.set_halign(Gtk.Align.START)
        summary.append(settlements_title)
        self._append_table(summary, screen.settlements)
        return summary

    def _utility_tab(self, utility):
        tab = self._tab_box()
        title = Gtk.Label(label=utility.title)
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("details-tab-title")
        title.set_halign(Gtk.Align.START)
        tab.append(title)

        if utility.account_text:
            account = Gtk.Label(label=utility.account_text)
            account.set_wrap(True)
            account.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            account.set_width_chars(1)
            account.add_css_class("value-label")
            account.set_halign(Gtk.Align.START)
            tab.append(account)
        if utility.readings:
            self._append_table(tab, utility.readings)
        if utility.calculation:
            self._append_table(tab, utility.calculation)
        elif utility.calculation_message:
            info = Gtk.Label(label=utility.calculation_message)
            info.set_wrap(True)
            info.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            info.set_width_chars(1)
            info.set_halign(Gtk.Align.START)
            info.set_wrap(True)
            info.add_css_class("value-label")
            tab.append(info)

        totals = Gtk.Grid()
        totals.add_css_class("details-grid")
        totals.set_row_spacing(0)
        totals.set_column_spacing(0)
        tab.append(totals)
        for row, (label, value) in enumerate(utility.totals):
            totals.attach(
                self._make_cell(label, is_bold=True),
                0,
                row,
                1,
                1,
            )
            totals.attach(
                self._make_cell(value, is_numeric=self._is_numeric(value)),
                1,
                row,
                1,
                1,
            )
        return tab

    def _append_table(self, container, table):
        grid = Gtk.Grid()
        grid.add_css_class("details-grid")
        grid.set_row_spacing(0)
        grid.set_column_spacing(0)
        container.append(grid)
        for column, heading in enumerate(table.headers):
            grid.attach(
                self._make_cell(heading, is_header=True),
                column,
                0,
                1,
                1,
            )
        for row, row_model in enumerate(table.rows, start=1):
            for column, value in enumerate(row_model.values):
                grid.attach(
                    self._make_cell(
                        value,
                        is_bold=row_model.role is RowRole.TOTAL,
                        is_numeric=self._is_numeric(value),
                    ),
                    column,
                    row,
                    1,
                    1,
                )

    @staticmethod
    def _make_cell(text, is_header=False, is_bold=False, is_numeric=False):
        label = Gtk.Label(label=str(text))
        label.set_halign(Gtk.Align.FILL)
        label.set_xalign(1 if is_numeric else 0)
        label.set_valign(Gtk.Align.FILL)
        label.set_hexpand(True)
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if is_header:
            label.add_css_class("details-grid-header")
        elif is_bold:
            label.add_css_class("details-grid-cell-bold")
        else:
            label.add_css_class("details-grid-cell")
        return label

    @staticmethod
    def _is_numeric(value):
        text = str(value).strip()
        return any(character.isdigit() for character in text) and (
            "грн" in text or text.replace(".", "").replace(",", "").isdigit()
        )

    @staticmethod
    def _tab_box():
        tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        tab.add_css_class("details-tab-content")
        return tab

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
