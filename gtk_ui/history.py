# pyright: reportMissingImports=false
from typing import Protocol

import gi

from core.households import HouseholdContext

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GLib, Graphene, Gsk, Gtk, Pango

from application.desktop.contract import (
    ActionKey,
    DesktopActionCommand,
    HistoryFilter,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)
from gtk_ui.form_style import action, card_header, content_card, heading_row
from gtk_ui.form_style import actions as action_area
from presentation.palette import palette_for

_STATUS_INK = {
    StatusTone.NEUTRAL: "secondary_ink",
    StatusTone.PREPAID: "warning_ink",
    StatusTone.UNPAID: "danger_ink",
    StatusTone.WARNING: "warning_ink",
}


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
        column_width = max(0, (width - (columns - 1) * 18) // columns)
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


class _PeriodBodyLayout(Gtk.LayoutManager):
    """Keep summaries and retained actions together across width changes."""

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _parts(self, widget):
        summary = widget.get_first_child()
        actions = summary.get_next_sibling()
        return [part for part in (summary, actions)
                if part.should_layout() and part.get_first_child() is not None
                and any(child.should_layout() for child in self._children(part))]

    @staticmethod
    def _children(widget):
        child = widget.get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()

    def _geometry(self, widget, width):
        parts = self._parts(widget)
        natural = [part.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for part in parts]
        horizontal = len(parts) == 2 and width >= sum(natural) + 16
        widths = [width - natural[1] - 16, natural[1]] if horizontal else [width] * len(parts)
        heights = [part.measure(Gtk.Orientation.VERTICAL, size)[1] for part, size in zip(parts, widths)]
        return parts, widths, heights, horizontal

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [part.measure(orientation, -1) for part in self._parts(widget)]
            return max((size[0] for size in sizes), default=0), sum(size[1] for size in sizes) + (16 if len(sizes) == 2 else 0), -1, -1
        _, _, heights, horizontal = self._geometry(widget, max(0, for_size))
        height = max(heights, default=0) if horizontal else sum(heights) + (16 if len(heights) == 2 else 0)
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        parts, widths, heights, horizontal = self._geometry(widget, width)
        for child in self._children(widget):
            if child.should_layout() and child not in parts:
                child.allocate(width, child.measure(Gtk.Orientation.VERTICAL, width)[0], -1, None)
        offset = 0
        for part, child_width, child_height in zip(parts, widths, heights):
            x = offset if horizontal else 0
            if horizontal and widget.get_direction() == Gtk.TextDirection.RTL:
                x = width - x - child_width
            y = (height - child_height) // 2 if horizontal else offset
            point = Graphene.Point()
            point.init(x, y)
            part.allocate(child_width, child_height, -1, Gsk.Transform().translate(point))
            offset += (child_width if horizontal else child_height) + 16


class _PeriodBody(Gtk.Box):
    def __init__(self, summaries, actions):
        super().__init__()
        self.set_layout_manager(_PeriodBodyLayout())
        self.append(summaries)
        self.append(actions)


class HistoryReader(Protocol):
    """Narrow type view of the existing DesktopWorkflow seam."""

    def history(self, filters: HistoryFilter | None = None) -> HistoryScreen: ...


class HistoryCallbacks(Protocol):
    def apply_retained_history_filter(self, filters: HistoryFilter, context: HouseholdContext | None) -> None: ...

    def open_retained_history_reversal(self, context: HouseholdContext, account_id: str, kind: str, fact_id: str) -> None: ...

    def open_retained_history_details(self, period: str, context: HouseholdContext | None) -> None: ...

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None: ...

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
        self._page = 0
        self._summary_labels: list[tuple[Gtk.Label, HistoryServiceSummary]] = []
        self._style_manager = None
        self._theme_handler = None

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
        self._root.connect("notify::root", self._on_root_changed)

    @property
    def widget(self):
        return self._root

    def _on_root_changed(self, _widget, _property):
        if self._style_manager is not None and self._theme_handler is not None:
            self._style_manager.disconnect(self._theme_handler)  # type: ignore[reportAttributeAccessIssue]
            self._style_manager = self._theme_handler = None
        if self._root.get_root() is not None:
            self._style_manager = Adw.StyleManager.get_for_display(self._root.get_display())
            self._theme_handler = self._style_manager.connect("notify::dark", self._repaint_summaries)
            self._repaint_summaries()

    def _palette(self):
        manager = self._style_manager or Adw.StyleManager.get_for_display(self._root.get_display())
        return palette_for(manager.get_dark())

    def _repaint_summaries(self, *_args):
        palette = self._palette()
        for label, summary in self._summary_labels:
            self._paint_summary(label, summary, palette)

    @staticmethod
    def _paint_summary(label, summary, palette):
        title_text = GLib.markup_escape_text(summary.title)
        status_text = GLib.markup_escape_text(summary.status_text)
        if summary.tone is StatusTone.PAID:
            value_role = "success_ink" if summary.covered_by_credit else "ink"
        else:
            value_role = _STATUS_INK[summary.tone]
        label.set_markup(
            f"<span size='small' foreground='{palette['ink']}'>"
            f"<b>{title_text}:</b> <span foreground='{palette[value_role]}'>"
            f"{status_text}</span></span>"
        )

    def refresh(self, filters=None):
        context = getattr(self._workflows, 'context', None)
        if getattr(self, '_context', None) != context:
            self._filters = HistoryFilter()
            self._page = 0
        if filters is not None:
            self._page = 0
        self._context = context
        self._filters = filters if filters is not None else getattr(self, '_filters', HistoryFilter())
        screen = self._workflows.history(self._filters) if self._filters != HistoryFilter() else self._workflows.history()
        self._validate_screen(screen)
        page_count = max(1, (len(screen.periods) + 11) // 12)
        self._page = min(self._page, page_count - 1)
        self._summary_labels.clear()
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

        start = self._page * 12
        for period in screen.periods[start:start + 12]:
            self._append_period(period, screen.context)

        if page_count > 1:
            pager = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            pager.set_halign(Gtk.Align.CENTER)
            previous = Gtk.Button(label="Попередня")
            previous.add_css_class("btn-secondary")
            previous.set_sensitive(self._page > 0)
            previous.connect("clicked", self._change_page, -1)
            pager.append(previous)
            pager.append(Gtk.Label(label=f"Сторінка {self._page + 1} з {page_count}"))
            next_button = Gtk.Button(label="Наступна")
            next_button.add_css_class("btn-secondary")
            next_button.set_sensitive(self._page + 1 < page_count)
            next_button.connect("clicked", self._change_page, 1)
            pager.append(next_button)
            self._box.append(pager)

    def _change_page(self, _button, offset):
        self._page += offset
        self.refresh()
        self._root.get_vadjustment().set_value(0)

    def _append_period(self, model, context):
        card = content_card()

        totals = Gtk.Label(label=f"Сплачено: {model.paid_total_display}")
        totals.add_css_class("status-badge-paid")
        card.append(card_header(model.title, totals))

        actions = action_area()
        actions.set_margin_top(0)
        for item in model.actions:
            button = Gtk.Button(label=item.label)
            button.add_css_class(f"btn-{item.tone.value}")
            button.set_sensitive(item.enabled)
            if item.disabled_reason:
                button.set_tooltip_text(item.disabled_reason)
            if item.enabled:
                button.connect(
                    "clicked",
                    lambda _button, period=item.command.period if item.command else model.period,
                    retained_context=item.command.context if item.command else context:
                        self._callbacks.open_retained_history_details(period, retained_context),
                )
            actions.append(button)

        summaries = _SummaryArea()
        summaries.set_halign(Gtk.Align.FILL)
        summaries.set_margin_top(4)
        card.append(_PeriodBody(summaries, actions))
        palette = self._palette()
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
            self._paint_summary(label, summary, palette)
            self._summary_labels.append((label, summary))
            summaries.append(label)

        if model.payment_targets:
            payments = action_area()
            for target in model.payment_targets:
                command = target.command
                if command is None:
                    continue
                action(
                    payments, target.label,
                    lambda retained=command: self._callbacks.perform_retained_dashboard_action(retained),
                    f"btn-{target.tone.value}",
                )
            card.append(payments)
        self._box.append(card)

    @staticmethod
    def _validate_screen(screen):
        for period in screen.periods:
            for item in period.actions:
                if item.key is not ActionKey.DETAILS:
                    raise ValueError(
                        f"Unsupported history action: {item.key!r}"
                    )

    @staticmethod
    def _clear_container(box):
        child = box.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            box.remove(child)
            child = next_child
