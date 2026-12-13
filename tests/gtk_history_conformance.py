# pyright: reportMissingImports=false

import unittest
from dataclasses import replace

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from application.desktop.contract import (
    ActionKey,
    ActionTone,
    HistoryAction,
    HistoryFilter,
    HistoryPeriod,
    HistoryScreen,
    HistoryServiceSummary,
    StatusTone,
)
from core.households import HouseholdContext
from gtk_ui.form_style import Adw
from gtk_ui.history import GtkHistory
from gtk_ui.styles import install_application_styles
from tests.parity.history_cases import (
    RecordingHistoryCallbacks,
    StubHistoryWorkflow,
    empty_history_screen,
    maximal_history_screen,
)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def labels(widget):
    return [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Label)
    ]


def buttons(widget, label=None):
    matches = [
        child for child in descendants(widget)
        if isinstance(child, Gtk.Button)
    ]
    if label is not None:
        matches = [
            button for button in matches
            if button.get_label() == label
        ]
    return matches


class GtkHistoryWorkflow(StubHistoryWorkflow):
    def history(self, filters=None):
        self.filters = filters
        return self.screen


class GtkHistoryConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def setUp(self):
        self.workflow = GtkHistoryWorkflow(maximal_history_screen())
        self.callbacks = RecordingHistoryCallbacks()
        self.history = GtkHistory(self.workflow, self.callbacks)
        self.history.refresh()
        self.window = Gtk.Window()

    def tearDown(self):
        self.window.destroy()

    def _present_in_shell(self, shell_width):
        page = self.history.widget
        parent = page.get_parent()
        if parent is self.window:
            self.window.set_child(None)
        elif parent is not None:
            parent.remove(page)
        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        sidebar = Gtk.Box()
        sidebar.set_size_request(200, -1)
        shell.append(sidebar)
        main = Gtk.Box()
        main.set_hexpand(True)
        main.append(page)
        shell.append(main)
        self.window.set_child(shell)
        self.window.set_size_request(shell_width, 700)  # type: ignore[reportAttributeAccessIssue]
        self.window.present()
        while GLib.MainContext.default().iteration(False):
            pass
        shell.allocate(shell_width, 700, -1, None)
        return main

    def _many_periods(self, count, context=None):
        screen = maximal_history_screen()
        template = screen.periods[0]
        return replace(screen, context=context, empty_message="Історія порожня" if count == 0 else None, periods=tuple(
            replace(template, period=f"period-{i:02}", title=f"Month {i:02}") for i in range(count)
        ))

    def _visible_months(self):
        return [label.get_text() for label in labels(self.history.widget)
                if label.get_text().startswith("Month ")]

    def test_page_population_and_boundaries(self):
        for count in (0, 1, 12, 13, 25):
            with self.subTest(count=count):
                self.workflow.screen = self._many_periods(count)
                self.history.refresh(HistoryFilter())
                self.assertEqual([f"Month {i:02}" for i in range(min(count, 12))], self._visible_months())
                if count <= 12:
                    self.assertFalse(buttons(self.history.widget, "Наступна"))
                    continue
                self.assertFalse(buttons(self.history.widget, "Попередня")[0].get_sensitive())
                observed = self._visible_months()
                while buttons(self.history.widget, "Наступна")[0].get_sensitive():
                    buttons(self.history.widget, "Наступна")[0].emit("clicked")
                    observed.extend(self._visible_months())
                self.assertEqual([f"Month {i:02}" for i in range(count)], observed)
                self.assertFalse(buttons(self.history.widget, "Наступна")[0].get_sensitive())
                buttons(self.history.widget, "Попередня")[0].emit("clicked")
                self.assertEqual(f"Month {12 if count == 25 else 0:02}", self._visible_months()[0])

    def test_page_state_context_and_retained_actions(self):
        context = HouseholdContext('household', 'synthetic-history', 3)
        self.workflow.context = context
        self.workflow.screen = self._many_periods(25, context)
        self.history.refresh(HistoryFilter(account_id='account'))
        buttons(self.history.widget, "Наступна")[0].emit("clicked")
        self.history.refresh()
        self.assertEqual("Month 12", self._visible_months()[0])
        buttons(self.history.widget, "Детально")[0].emit("clicked")
        self.assertEqual(('period-12', context), self.callbacks.retained)
        buttons(self.history.widget, "Експорт")[0].emit("clicked")
        self.assertEqual(context, self.callbacks.retained)
        self.history.refresh(HistoryFilter(account_id='account'))
        self.assertEqual("Month 00", self._visible_months()[0])
        buttons(self.history.widget, "Наступна")[0].emit("clicked")
        buttons(self.history.widget, "Наступна")[0].emit("clicked")
        self.workflow.screen = self._many_periods(13, context)
        self.history.refresh()
        self.assertEqual(["Month 12"], self._visible_months())
        self.workflow.screen = self._many_periods(0, context)
        self.history.refresh()
        self.assertFalse(self._visible_months())
        self.workflow.screen = self._many_periods(25, context)
        self.history.refresh()
        self.assertEqual("Month 00", self._visible_months()[0])
        buttons(self.history.widget, "Наступна")[0].emit("clicked")
        self.workflow.context = replace(context, selection_generation=4)
        self.workflow.screen = self._many_periods(25, self.workflow.context)
        self.history.refresh()
        self.assertEqual("Month 00", self._visible_months()[0])
        self.assertEqual(HistoryFilter(), self.history._filters)

    def test_invalid_off_page_action_preserves_current_render(self):
        screen = self._many_periods(13)
        self.workflow.screen = screen
        self.history.refresh()
        invalid = replace(screen.periods[-1], actions=(HistoryAction(ActionKey.PAY, "Сплатити", ActionTone.SUCCESS),))
        self.workflow.screen = replace(screen, periods=screen.periods[:-1] + (invalid,))
        with self.assertRaisesRegex(ValueError, "Unsupported history action"):
            self.history.refresh()
        self.assertEqual([f"Month {i:02}" for i in range(12)], self._visible_months())

    def test_month_title_uses_available_natural_width(self):
        from dataclasses import replace

        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        screen = maximal_history_screen()
        for text in ('Вересень 2026', 'Надзвичайно довга повна назва звітного місяця ' * 8):
            self.workflow.screen = replace(screen, periods=(replace(screen.periods[0], title=text),))
            self.history.refresh()
            title = next(label for label in labels(self.history.widget) if label.get_text() == text)
            for width in (450, 760, 1200):
                with self.subTest(text=text[:20], width=width):
                    self.window.destroy()
                    self.window = Gtk.Window()
                    main = self._present_in_shell(width + 200)
                    settle()
                    self.assertEqual(width, main.get_width())
                    self.assertEqual(text, title.get_text())
                    header = title.get_parent()
                    total = title.get_next_sibling()
                    card = header.get_parent()
                    detail = buttons(card, 'Детально')[0]
                    body = card.get_last_child()
                    summaries = body.get_first_child()
                    footer = body.get_last_child()
                    self.assertIs(summaries.get_next_sibling(), footer)
                    self.assertIs(detail.get_parent(), footer)
                    a = summaries.compute_bounds(body)[1]
                    b = footer.compute_bounds(body)[1]
                    self.assertTrue(a.get_x() + a.get_width() <= b.get_x() or a.get_y() + a.get_height() <= b.get_y())
                    self.assertTrue(total.has_css_class('status-badge-paid'))
                    total_rect = total.compute_bounds(header)[1]
                    detail_rect = detail.compute_bounds(footer)[1]
                    self.assertLessEqual(title.compute_bounds(header)[1].get_x() + title.get_width(), total_rect.get_x())
                    self.assertLessEqual(total_rect.get_x() + total_rect.get_width(), header.get_width())
                    self.assertLessEqual(detail_rect.get_x() + detail_rect.get_width(), footer.get_width())
                    self.assertTrue(title.compute_bounds(main)[0])
                    self.assertLessEqual(title.compute_bounds(main)[1].get_x() + title.get_width(), width)
                    if text == 'Вересень 2026':
                        self.assertEqual(1, title.get_layout().get_line_count())
                        self.assertGreaterEqual(title.get_width(), title.measure(Gtk.Orientation.HORIZONTAL, -1)[1])
                    else:
                        self.assertGreater(title.get_layout().get_line_count(), 1)

    def test_inline_summary_colors_repaint_on_the_same_labels(self):
        display = self.window.get_display()
        manager = Adw.StyleManager.get_for_display(display)
        original = manager.get_color_scheme()
        install_application_styles(display)
        cases = {
            "paid": ("#293543", "#E1E6ED"),
            "prepaid": ("#89652F", "#E9CC96"),
            "warning": ("#89652F", "#E9CC96"),
            "unpaid": ("#943F46", "#F0B4B8"),
            "neutral": ("#4B5563", "#CFD6DF"),
            "кредит": ("#38634D", "#A7D7BB"),
        }
        try:
            manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            self._present_in_shell(1000)
            summaries = {item.get_text().split("<", 1)[1].split(">", 1)[0]: item
                         for item in labels(self.history.widget) if item.get_text().startswith("Послуга <")}
            self.assertEqual(set(cases), set(summaries))
            lines = {item: item.get_layout().get_line_count() for item in summaries.values()}
            for index, scheme, ink in (
                (0, Adw.ColorScheme.FORCE_LIGHT, "#293543"),
                (1, Adw.ColorScheme.FORCE_DARK, "#E1E6ED"),
            ):
                manager.set_color_scheme(scheme)
                self.assertEqual(lines, {item: item.get_layout().get_line_count() for item in summaries.values()})
                for key, item in summaries.items():
                    self.assertTrue(item.get_mapped())
                    self.assertEqual(Pango.WrapMode.WORD_CHAR, item.get_wrap_mode())
                    layout = item.get_layout()
                    attrs = layout.get_attributes()
                    self.assertIsNotNone(attrs)
                    iterator = attrs.get_iterator()
                    title_color = iterator.get(Pango.AttrType.FOREGROUND)
                    self.assertEqual(ink.lower(), self._foreground_hex(title_color))
                    value_start = len(item.get_text().split(": ", 1)[0].encode()) + 2
                    while iterator.range()[1] <= value_start:
                        self.assertTrue(iterator.next())
                    value_color = iterator.get(Pango.AttrType.FOREGROUND)
                    self.assertEqual(cases[key][index].lower(), self._foreground_hex(value_color))
        finally:
            manager.set_color_scheme(original)

    @staticmethod
    def _foreground_hex(attribute):
        color = attribute.as_color().color
        return f"#{color.red >> 8:02x}{color.green >> 8:02x}{color.blue >> 8:02x}"

    def test_maximal_screen_renders_periods_summaries_and_styles(self):
        text = {label.get_text() for label in labels(self.history.widget)}
        self.assertTrue({
            "Історія платежів",
            "Червень 2026",
            "Травень 2026",
            "Сплачено: <123.45> & грн",
            "Сплачено: 0.00 грн",
        }.issubset(text))
        for tone in StatusTone:
            self.assertIn(
                f"Послуга <{tone.value}>: Статус & {tone.value}",
                text,
            )

        widgets = list(descendants(self.history.widget))
        self.assertTrue(any(
            widget.has_css_class("main-content-card")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("btn-secondary")
            for widget in widgets
        ))
        self.assertTrue(any(
            widget.has_css_class("btn-warning")
            for widget in widgets
        ))

    def test_export_details_and_disabled_action_contract(self):
        buttons(self.history.widget, "Експорт")[0].emit("clicked")
        buttons(self.history.widget, "Детально")[0].emit("clicked")
        disabled = buttons(self.history.widget, "Недоступно")[0]

        self.assertFalse(disabled.get_sensitive())
        self.assertEqual("Немає деталей", disabled.get_tooltip_text())
        disabled.emit("clicked")
        self.assertEqual([
            ("export",),
            ("details", "2026-06"),
        ], self.callbacks.calls)

    def test_refresh_replaces_stale_periods_with_empty_message(self):
        self.workflow.screen = empty_history_screen()

        self.history.refresh()

        text = {label.get_text() for label in labels(self.history.widget)}
        self.assertIn("Історія порожня", text)
        self.assertNotIn("Червень 2026", text)

    def test_action_owned_by_another_screen_fails_during_render(self):
        screen = maximal_history_screen()
        period = screen.periods[0]
        invalid_period = HistoryPeriod(
            period=period.period,
            title=period.title,
            paid_total_display=period.paid_total_display,
            services=period.services,
            actions=(
                HistoryAction(
                    ActionKey.PAY,
                    "Сплатити",
                    ActionTone.SUCCESS,
                ),
            ),
        )
        self.workflow.screen = HistoryScreen(
            title=screen.title,
            periods=(invalid_period,),
            empty_message=None,
            export_label=screen.export_label,
        )

        with self.assertRaisesRegex(ValueError, "Unsupported history action"):
            self.history.refresh()
        self.assertIn(
            "Червень 2026",
            {label.get_text() for label in labels(self.history.widget)},
        )

    def test_service_summaries_wrap_and_scroll_content_has_bottom_breathing_room(self):
        """Long service summaries must wrap predictably and not meet the viewport edge."""
        summary_grids = [
            widget for widget in descendants(self.history.widget)
            if widget.has_css_class("history-summaries-grid")
        ]
        self.assertTrue(summary_grids)
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        self._present_in_shell(1024)
        settle()
        box = self.history._box
        last = box.get_last_child()
        _, outer = box.compute_bounds(self.window)
        _, inner = last.compute_bounds(self.window)
        self.assertGreaterEqual(round(outer.get_y() + outer.get_height() - inner.get_y() - inner.get_height()), 24)

    def test_service_summary_labels_have_bounded_localized_wrapping(self):
        """A long localized status must wrap inside a predictable summary column."""
        grid = next(
            widget for widget in descendants(self.history.widget)
            if widget.has_css_class("history-summaries-grid")
        )
        summary_labels = labels(grid)
        self.assertTrue(summary_labels)
        self.assertTrue(all(label.get_wrap() for label in summary_labels))
        self.assertTrue(all(
            label.get_wrap_mode() is Pango.WrapMode.WORD_CHAR
            for label in summary_labels
        ))
        self.assertTrue(all(
            1 <= label.get_size_request()[0] <= 320
            for label in summary_labels
        ))

    def _ordinary_summaries(self, count=5, long=False):
        names = ('Електрика', 'Газ', 'Розподіл газу', 'Вода', 'Вивіз сміття', 'Вода друга', 'Газ другий')
        services = tuple(HistoryServiceSummary(
            name + (' / Повна назва рахунку ' * 8 if long else ''),
            'Сплачено' + (' повний довгий статус ' * 8 if long else ''), StatusTone.PAID,
        ) for name in names[:count])
        screen = maximal_history_screen()
        self.workflow.screen = replace(screen, context=HouseholdContext('household', 'synthetic-history', 3),
                                       periods=(replace(screen.periods[0], services=services),))
        self.history.refresh()
        return next(node for node in descendants(self.history.widget)
                    if node.has_css_class('history-summaries-grid'))

    def _rects(self, area):
        result = []
        for child in children(area):
            if child.should_layout():
                ok, rect = child.compute_bounds(area)
                self.assertTrue(ok)
                result.append((round(rect.get_x()), round(rect.get_y()),
                               round(rect.get_width()), round(rect.get_height())))
        return result

    def _assert_summary_geometry(self, area, columns, rtl=False):
        rects = self._rects(area)
        self.assertEqual(columns, len({r[0] for r in rects}))
        if not rects:
            self.assertEqual(0, area.get_height())
            self.assertEqual((0, 0), tuple(area.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]))
        for x, y, w, h in rects:
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(x + w, area.get_width())
            self.assertLessEqual(y + h, area.get_height())
        self.assertLessEqual(len({r[2] for r in rects}), 1)
        xs = sorted({r[0] for r in rects})
        for left, right in zip(xs, xs[1:]):
            self.assertEqual(18, right - left - rects[0][2])
        rows = sorted({r[1] for r in rects})
        for top, bottom in zip(rows, rows[1:]):
            self.assertEqual(8, bottom - top - max(r[3] for r in rects if r[1] == top))
        if rects:
            self.assertEqual(area.get_width() if rtl else 0,
                             max(r[0] + r[2] for r in rects) if rtl else min(xs))
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                self.assertTrue(a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0]
                                or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])
        return rects

    def test_desktop_fifth_summary_occupies_third_column(self):
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        area = self._ordinary_summaries()
        for width in (760, 1200, 450):
            self.window.destroy()
            self.window = Gtk.Window()
            main = self._present_in_shell(width + 200)
            settle()
            self.assertEqual(width, main.get_width())
            self.assertEqual(width, self.history.widget.get_width())
            natural = max(child.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for child in children(area))
            expected = 3 if area.get_width() >= 3 * natural + 36 else 2 if area.get_width() >= 2 * natural + 18 else 1
            if expected == 3:
                actual = self._rects(area)
                self.assertGreater(actual[4][0], actual[1][0])
                self.assertEqual(actual[0][1], actual[4][1])
            rects = self._assert_summary_geometry(area, expected)
            if expected == 3:
                right_edge = max(x + width for x, _, width, _ in rects)
                self.assertLessEqual(area.get_width() - right_edge, 2)
                self.assertEqual(rects[0][1], rects[1][1])
                self.assertEqual(rects[2][1], rects[3][1])
                self.assertEqual(rects[0][0], rects[2][0])
                self.assertEqual(rects[1][0], rects[3][0])
                self.assertEqual(rects[0][1], rects[4][1])
                self.assertGreater(rects[4][0], rects[1][0])

    def test_period_body_threshold_rtl_empty_actions_and_wrapping(self):
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        for long in (False, True):
            area = self._ordinary_summaries(long=long)
            body = area.get_parent()
            actions = body.get_last_child()
            retained = tuple(descendants(body))
            threshold = area.measure(Gtk.Orientation.HORIZONTAL, -1)[1] + actions.measure(Gtk.Orientation.HORIZONTAL, -1)[1] + 16
            for rtl in (False, True):
                body.set_direction(Gtk.TextDirection.RTL if rtl else Gtk.TextDirection.LTR)
                for width in (threshold - 1, threshold):
                    height = body.measure(Gtk.Orientation.VERTICAL, width)[1]
                    body.allocate(width, height, -1, None)
                    settle()
                    a, b = area.compute_bounds(body)[1], actions.compute_bounds(body)[1]
                    if width < threshold:
                        self.assertEqual(16, round(b.get_y() - a.get_y() - a.get_height()))
                    elif rtl:
                        self.assertEqual(16, round(a.get_x() - b.get_x() - b.get_width()))
                    else:
                        self.assertEqual(16, round(b.get_x() - a.get_x() - a.get_width()))
                    self.assertEqual(retained, tuple(descendants(body)))
            actions.get_first_child().set_visible(False)
            width = 450
            self.assertEqual(area.measure(Gtk.Orientation.VERTICAL, width)[1], body.measure(Gtk.Orientation.VERTICAL, width)[1])

    def test_summary_variants_thresholds_rtl_visibility_and_identity(self):
        from gtk_ui.styles import install_application_styles
        from tests.gtk_form_style_conformance import settle
        install_application_styles(self.window.get_display())
        self._present_in_shell(1400)
        settle()
        for count in range(8):
            for long in (False, True):
                area = self._ordinary_summaries(count, long)
                settle()
                original = list(children(area))
                texts = [child.get_text() for child in original]
                natural = max((child.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for child in original), default=0)
                widths = (max(1, 2 * natural + 17), 2 * natural + 18,
                          max(1, 3 * natural + 35), 3 * natural + 36, max(1, 2 * natural + 17))
                for rtl in (False, True):
                    area.set_direction(Gtk.TextDirection.RTL if rtl else Gtk.TextDirection.LTR)
                    for width in widths:
                        height = area.measure(Gtk.Orientation.VERTICAL, width)[1]
                        area.allocate(width, height, -1, None)
                        expected = 3 if count >= 5 and width >= 3 * natural + 36 else 2 if count >= 2 and width >= 2 * natural + 18 else min(1, count)
                        rects = self._assert_summary_geometry(area, expected, rtl)
                        coordinates = ((0, 0), (1, 0), (0, 1), (1, 1), (2, 0), (2, 1), (0, 2))
                        for index, rect in enumerate(rects):
                            column, row = coordinates[index] if expected == 3 else (index % expected, index // expected)
                            xs = sorted({r[0] for r in rects}, reverse=rtl)
                            ys = sorted({r[1] for r in rects})
                            self.assertEqual((xs[column], ys[row]), rect[:2])
                        self.assertEqual(original, list(children(area)))
                        self.assertEqual(texts, [child.get_text() for child in children(area)])
                        self.assertTrue(all(child.get_wrap_mode() == Pango.WrapMode.WORD_CHAR for child in original))
                if original:
                    original[-1].set_visible(False)
                    width = max(1, 3 * natural + 36)
                    height = area.measure(Gtk.Orientation.VERTICAL, width)[1]
                    area.allocate(width, height, -1, None)
                    visible = original[:-1]
                    visible_natural = max((child.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for child in visible), default=0)
                    visible_count = count - 1
                    expected = 3 if visible_count >= 5 and width >= 3 * visible_natural + 36 else 2 if visible_count >= 2 and width >= 2 * visible_natural + 18 else min(1, visible_count)
                    self._assert_summary_geometry(area, expected, rtl)
                    self.assertEqual(count - 1, len(self._rects(area)))
                    original[-1].set_visible(True)
                    area.allocate(width, area.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
                    self.assertEqual(count, len(self._rects(area)))
                    self.assertEqual(original, list(children(area)))
        buttons(self.history.widget, 'Експорт')[0].emit('clicked')
        self.assertEqual(self.workflow.screen.context, self.callbacks.retained)
        buttons(self.history.widget, 'Детально')[0].emit('clicked')
        self.assertEqual([('export',), ('details', '2026-06')], self.callbacks.calls)
        self.assertEqual(('2026-06', self.workflow.screen.context), self.callbacks.retained)

    def test_desktop_shell_allocates_history_cards_inside_main_pane(self):
        """History keeps vertical-only scrolling at the two supported desktop widths."""
        for shell_width in (1024, 1200):
            with self.subTest(shell_width=shell_width):
                main = self._present_in_shell(shell_width)
                self.assertEqual(shell_width - 200, main.get_width())
                self.assertEqual(Gtk.PolicyType.NEVER, self.history.widget.get_policy()[0])
                for button in buttons(self.history.widget, "Детально"):
                    visible, bounds = button.compute_bounds(main)
                    self.assertTrue(visible)
                    self.assertLessEqual(bounds.get_x() + bounds.get_width(), main.get_width())


if __name__ == "__main__":
    unittest.main()
