# pyright: reportMissingImports=false
from typing import Protocol

import gi

from core.households import HouseholdContext

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from application.desktop_contract import ActionKey, HistoryScreen
from ui.styles import HISTORY_TONE_COLORS


class HistoryReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def history(self) -> HistoryScreen: ...


class HistoryCallbacks(Protocol):
    def open_retained_history_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def open_retained_history_export(self, context: HouseholdContext | None) -> None: ...


class GtkHistory:
    """GTK adapter for the complete history screen."""

    def __init__(
        self,
        workflows: HistoryReader,
        callbacks: HistoryCallbacks,
    ):
        self._workflows = workflows
        self._callbacks = callbacks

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
        self._box.set_margin_bottom(24)
        self._root.set_child(self._box)

    @property
    def widget(self):
        return self._root

    def refresh(self):
        screen = self._workflows.history()
        self._validate_screen(screen)
        self._clear_container(self._box)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        title = Gtk.Label(label=screen.title)
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        header.append(title)

        export = Gtk.Button(label=screen.export_label)
        export.add_css_class("btn-secondary")
        export.set_valign(Gtk.Align.CENTER)
        export.connect(
            "clicked",
            lambda _button, context=screen.context: self._callbacks.open_retained_history_export(context),
        )
        header.append(export)
        self._box.append(header)

        if screen.empty_message:
            self._box.append(Gtk.Label(label=screen.empty_message))
            return

        for period in screen.periods:
            self._append_period(period, screen.context)

    def _append_period(self, model, context):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        top_row.set_valign(Gtk.Align.CENTER)
        card.append(top_row)

        title = Gtk.Label(label=model.title)
        title.add_css_class("card-title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        top_row.append(title)

        paid_total = GLib.markup_escape_text(model.paid_total_display)
        totals = Gtk.Label()
        totals.set_markup(
            f"<span size='medium'>Сплачено: "
            f"<span foreground='#15803d'><b>{paid_total}</b></span></span>"
        )
        totals.set_margin_end(15)
        totals.set_valign(Gtk.Align.CENTER)
        top_row.append(totals)

        actions = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
        )
        top_row.append(actions)
        for action in model.actions:
            button = Gtk.Button(label=action.label)
            button.add_css_class(f"btn-{action.tone.value}")
            button.set_sensitive(action.enabled)
            if action.disabled_reason:
                button.set_tooltip_text(action.disabled_reason)
            if action.enabled:
                button.connect(
                    "clicked",
                    lambda _button, period=action.command.period if action.command else model.period,
                    retained_context=action.command.context if action.command else context:
                        self._callbacks.open_retained_history_details(period, retained_context),
                )
            actions.append(button)

        summaries = Gtk.Grid()
        summaries.add_css_class("history-summaries-grid")
        summaries.set_halign(Gtk.Align.START)
        summaries.set_column_spacing(18)
        summaries.set_row_spacing(8)
        summaries.set_margin_top(4)
        card.append(summaries)
        for index, summary in enumerate(model.services):
            label = Gtk.Label()
            label.set_halign(Gtk.Align.START)
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_size_request(220, -1)
            title_text = GLib.markup_escape_text(summary.title)
            status_text = GLib.markup_escape_text(summary.status_text)
            color = HISTORY_TONE_COLORS[summary.tone.value]
            label.set_markup(
                f"<span size='small' foreground='{color}'>"
                f"<b>{title_text}:</b> {status_text}</span>"
            )
            summaries.attach(label, index % 2, index // 2, 1, 1)

        self._box.append(card)

    @staticmethod
    def _validate_screen(screen):
        for period in screen.periods:
            for action in period.actions:
                if action.key is not ActionKey.DETAILS:
                    raise ValueError(
                        f"Unsupported history action: {action.key!r}"
                    )

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
