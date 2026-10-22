# pyright: reportMissingImports=false
from typing import Protocol

import gi

from core.households import HouseholdContext

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Graphene, Gsk, Gtk, Pango

from application.desktop_contract import ActionKey, HistoryScreen
from ui.form_style import actions as action_area
from ui.form_style import content_card, heading_row
from ui.styles import HISTORY_TONE_COLORS


class _SummaryLayout(Gtk.LayoutManager):
    """Fit ordered period summaries into one, two or three readable columns."""

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _children(self, widget):
        result = []
        child = widget.get_first_child()
        while child is not None:
            if child.should_layout():
                result.append(child)
            child = child.get_next_sibling()
        return result

    def _request(self, children):
        sizes = [child.measure(Gtk.Orientation.HORIZONTAL, -1) for child in children]
        minimum = max((size[0] for size in sizes), default=0)
        natural = max((size[1] for size in sizes), default=0)
        preferred = 3 if len(children) >= 5 else 2 if len(children) >= 2 else len(children)
        return minimum, natural, preferred * natural + max(0, preferred - 1) * 18

    def _geometry(self, widget, width):
        children = self._children(widget)
        _, natural, request = self._request(children)
        if width < 0:
            width = request
        count = len(children)
        columns = (3 if count >= 5 and width >= 3 * natural + 36 else
                   2 if count >= 2 and width >= 2 * natural + 18 else 1)
        column_width = max(0, min(natural, (width - (columns - 1) * 18) // columns))
        positions = []
        heights = []
        for index, child in enumerate(children):
            if columns == 3:
                column, row = ((0, 0), (1, 0), (0, 1), (1, 1), (2, 0), (2, 1))[index % 6]
                row += (index // 6) * 2
            else:
                column, row = index % columns, index // columns
            while len(heights) <= row:
                heights.append(0)
            heights[row] = max(heights[row], child.measure(Gtk.Orientation.VERTICAL, column_width)[1])
            positions.append((column, row))
        return children, positions, column_width, heights

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum, _, natural = self._request(self._children(widget))
            return minimum, natural, -1, -1
        _, _, _, heights = self._geometry(widget, for_size)
        height = sum(heights) + max(0, len(heights) - 1) * 8
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        children, positions, column_width, heights = self._geometry(widget, width)
        offsets = []
        y = 0
        for row_height in heights:
            offsets.append(y)
            y += row_height + 8
        rtl = widget.get_direction() == Gtk.TextDirection.RTL
        for child, (column, row) in zip(children, positions):
            x = column * (column_width + 18)
            if rtl:
                x = width - x - column_width
            point = Graphene.Point()
            point.init(x, offsets[row])
            child.allocate(column_width, heights[row], -1, Gsk.Transform().translate(point))


class _SummaryArea(Gtk.Box):
    def __init__(self):
        super().__init__()
        self.add_css_class("history-summaries-grid")
        self.set_layout_manager(_SummaryLayout())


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
            spacing=24,
        )
        self._box.add_css_class("dashboard-container")
        self._root.set_child(self._box)

    @property
    def widget(self):
        return self._root

    def refresh(self):
        screen = self._workflows.history()
        self._validate_screen(screen)
        self._clear_container(self._box)

        title = Gtk.Label(label=screen.title)
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("card-title")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)

        export = Gtk.Button(label=screen.export_label)
        export.add_css_class("btn-secondary")
        export.set_valign(Gtk.Align.CENTER)
        export.connect(
            "clicked",
            lambda _button, context=screen.context: self._callbacks.open_retained_history_export(context),
        )
        commands = action_area()
        commands.set_margin_top(0)
        commands.append(export)
        self._box.append(heading_row(title, commands))

        if screen.empty_message:
            empty = Gtk.Label(label=screen.empty_message, wrap=True, width_chars=1)
            empty.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self._box.append(empty)
            return

        for period in screen.periods:
            self._append_period(period, screen.context)

    def _append_period(self, model, context):
        card = content_card()

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        top_row.set_valign(Gtk.Align.CENTER)
        card.append(top_row)

        title = Gtk.Label(label=model.title)
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_width_chars(1)
        title.add_css_class("card-title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.FILL)
        title.set_xalign(0)
        top_row.append(title)

        paid_total = GLib.markup_escape_text(model.paid_total_display)
        totals = Gtk.Label()
        totals.set_wrap(True)
        totals.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        totals.set_width_chars(1)
        totals.set_markup(
            f"<span size='medium'>Сплачено: "
            f"<span foreground='#15803d'><b>{paid_total}</b></span></span>"
        )
        totals.set_margin_end(15)
        totals.set_valign(Gtk.Align.CENTER)
        top_row.append(totals)

        actions = action_area()
        actions.set_margin_top(0)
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

        summaries = _SummaryArea()
        summaries.set_halign(Gtk.Align.FILL)
        summaries.set_margin_top(4)
        card.append(summaries)
        for summary in model.services:
            label = Gtk.Label()
            label.set_halign(Gtk.Align.FILL)
            label.set_xalign(0)
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_size_request(1, -1)
            label.set_max_width_chars(24)
            label.set_width_chars(1)
            label.set_hexpand(True)
            title_text = GLib.markup_escape_text(summary.title)
            status_text = GLib.markup_escape_text(summary.status_text)
            color = HISTORY_TONE_COLORS[summary.tone.value]
            label.set_markup(
                f"<span size='small' foreground='{color}'>"
                f"<b>{title_text}:</b> {status_text}</span>"
            )
            summaries.append(label)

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
