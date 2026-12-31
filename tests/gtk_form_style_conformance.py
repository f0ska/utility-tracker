"""Construct and realize the shared native form contract."""
# pyright: reportMissingImports=false
# ruff: noqa: E402
import time
import unittest

import gi

from tests.gtk_x11 import window_xid

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Pango

from gtk_ui.controls import KeyDropDown
from gtk_ui.form_style import (
    FormPage,
    action,
    choice_row,
    entry_row,
    feedback,
    show_error,
)


def assert_muted_breadcrumb(test, heading, parent):
    prefix = f'{parent} > '
    test.assertTrue(heading.get_text().startswith(prefix))
    muted = [attribute for attribute in heading.get_layout().get_attributes().get_attributes()
             if attribute.klass.type == Pango.AttrType.FOREGROUND_ALPHA]
    test.assertEqual([(0, len(prefix.encode()))], [(a.start_index, a.end_index) for a in muted])


def settle():
    from gi.repository import GLib
    for _ in range(35):
        while GLib.MainContext.default().iteration(False):
            pass
        time.sleep(.005)


class GtkFormStyleConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def test_choice_cuts_a_long_path_without_widening_the_window(self):
        from tests.gtk_layout_polish_conformance import capture

        folder = '/home/' + 'household-archive/' * 7
        page = FormPage('Форма', modal=True)
        control = KeyDropDown()
        control.replace_choices([(name, f'{folder}{name}.sqlite3') for name in ('first', 'other')])
        choice_row(page.add_section('Поля'), 'База даних', control)
        window = Gtk.Window(default_width=450, default_height=400, child=page.widget)
        self.addCleanup(window.destroy)
        window.present()
        settle()
        self.assertEqual(450, window.get_width())
        first = capture(window, 'choice-long-first')
        control.set_selected_key('other')
        settle()
        self.assertNotEqual(first.tobytes(), capture(window, 'choice-long-other').tobytes())

        caption = control.create_pango_layout(f'{folder}other.sqlite3')
        self.assertGreater(control.measure(Gtk.Orientation.HORIZONTAL, -1)[1], caption.get_pixel_size()[0])

    def test_native_fields_choices_and_responsive_actions_at_both_widths(self):
        for width in (450, 760):
            with self.subTest(width=width):
                page = FormPage('Форма', modal=True)
                group = page.add_section('Поля')
                entry = entry_row(group, 'Сума, грн', ' 123,45 ', help_text='Допомога')
                locked = entry_row(group, 'Період', '2026-02', editable=False, lock_reason='Збережений період')
                control = KeyDropDown()
                control.replace_choices([('', 'Без рахунку'), ('a', 'Однаково'), ('b', 'Однаково')])
                choice_row(group, 'Рахунок', control)
                control.set_selected_key('b')
                control.replace_choices([('b', 'Однаково'), ('', 'Без рахунку')])
                self.assertEqual('b', control.get_selected_key())
                footer = page.add_actions()
                calls = []
                cancel = action(footer, 'Скасувати', lambda: calls.append('cancel'))
                save = action(footer, 'Зберегти зміни та підтвердити налаштування рахунків', lambda: calls.append(entry.get_text()), 'btn-primary')
                window = Gtk.Window(default_width=width, default_height=400)
                try:
                    window.set_child(page.widget)
                    window.present()
                    settle()
                    self.assertEqual(width, window.get_width())
                    self.assertEqual(' 123,45 ', entry.get_text())
                    self.assertIsInstance(entry, Gtk.Entry)
                    caption = entry.get_parent().get_first_child()
                    self.assertEqual('Сума, грн', caption.get_text())
                    self.assertIs(caption.get_mnemonic_widget(), entry)
                    self.assertTrue(caption.get_wrap())
                    self.assertTrue(Gtk.test_accessible_has_property(entry, Gtk.AccessibleProperty.LABEL))
                    self.assertFalse(locked.get_sensitive())
                    self.assertEqual('Збережений період', locked.get_tooltip_text())
                    horizontal = sum(button.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for button in (cancel, save)) + 6 <= footer.get_width()
                    bottom = 0
                    for button in (cancel, save):
                        ok, rect = button.compute_bounds(footer)
                        self.assertTrue(ok)
                        if horizontal:
                            self.assertEqual(0, rect.get_y())
                        else:
                            self.assertGreaterEqual(rect.get_y(), bottom)
                        self.assertGreater(rect.get_height(), 0)
                        self.assertGreater(button.get_child().get_width(), 0)
                        self.assertGreater(button.get_child().get_height(), 0)
                        self.assertGreaterEqual(rect.get_x(), 0)
                        self.assertLessEqual(rect.get_x() + rect.get_width(), footer.get_width() + 1)
                        self.assertEqual(Gtk.Align.END, button.get_halign())
                        bottom = rect.get_y() + rect.get_height()
                    self.assertTrue(save.has_css_class('suggested-action'))
                    cancel.emit('clicked')
                    self.assertEqual(['cancel'], calls)
                    save.emit('clicked')
                    self.assertEqual(['cancel', ' 123,45 '], calls)
                    control.replace_choices([])
                    self.assertFalse(control.get_visible())
                    control.replace_choices([('', '')])
                    self.assertTrue(control.get_visible())
                    self.assertEqual('', control.get_selected_key())
                finally:
                    window.destroy()

    def test_field_card_and_action_allocated_rhythm(self):
        from gtk_ui.form_style import actions
        from gtk_ui.styles import install_application_styles
        for width in (450, 760):
            page = FormPage('Shared cards')
            group = page.add_section('Fields', 'Section description')
            first = entry_row(group, 'First', help_text='Wrapped hint ' * 12)
            second = entry_row(group, 'Second')
            area = actions()
            group.add(area)
            action(area, 'Save', lambda: None)
            footer = page.add_actions()
            action(footer, 'Close', lambda: None)
            window = Gtk.Window(default_width=width, default_height=800)
            install_application_styles(window.get_display())
            try:
                window.set_child(page.widget)
                window.present()
                settle()
                def bounds(node):
                    ok, rect = node.compute_bounds(window)
                    self.assertTrue(ok)
                    return rect
                def gap(left, right):
                    a, b = bounds(left), bounds(right)
                    return round(b.get_y() - a.get_y() - a.get_height())
                field = first.get_parent()
                caption = field.get_first_child()
                hint = first.get_next_sibling()
                def descendants(node):
                    child = node.get_first_child()
                    while child is not None:
                        yield child
                        yield from descendants(child)
                        child = child.get_next_sibling()
                description = next(n for n in descendants(group)
                                   if isinstance(n, Gtk.Label) and n.get_text() == 'Section description')
                self.assertEqual(16, gap(description, field))
                self.assertEqual(8, gap(caption, first))
                self.assertEqual(8, gap(first, hint))
                self.assertEqual(16, gap(field, second.get_parent()))
                self.assertEqual(16, gap(second.get_parent(), area))
                self.assertEqual(24, gap(page.header, group))
                self.assertEqual(16, gap(group, footer))
                a, b = bounds(group), bounds(field)
                self.assertEqual(21, round(b.get_x() - a.get_x()))
                self.assertEqual(21, round(a.get_x() + a.get_width() - b.get_x() - b.get_width()))
                self.assertEqual(16, footer.get_margin_top())
                self.assertEqual(38, round(bounds(first).get_height()))
                group.remove(field)
                settle()
                self.assertEqual(0, second.get_parent().get_margin_top())
            finally:
                window.destroy()

    def test_inline_heading_commands_wrap_beside_long_title(self):
        from gtk_ui.form_style import actions, heading_row
        for width in (402, 712):
            title = Gtk.Label(label='Рахунки оселі, включно з попередніми')
            commands = actions()
            calls = []
            row = heading_row(title, commands)
            buttons = [action(commands, caption, lambda c=caption: calls.append(c)) for caption in
                       ('Новий постачальник', 'Новий особовий рахунок', 'Новий фінансовий рахунок')]
            window = Gtk.Window(default_width=width, default_height=300)
            try:
                window.set_child(row)
                window.present()
                settle()
                row.allocate(width, row.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
                nodes = [title, *buttons]
                rectangles = [node.compute_bounds(row)[1] for node in nodes]
                for rect in rectangles:
                    self.assertGreater(rect.get_width(), 0)
                    self.assertGreaterEqual(rect.get_x(), 0)
                    self.assertLessEqual(rect.get_x() + rect.get_width(), width)
                    self.assertLessEqual(abs(rect.get_y() + rect.get_height() / 2 - row.get_height() / 2), 1)
                for first, second in zip(rectangles, rectangles[1:]):
                    self.assertEqual(16 if first is rectangles[0] else 6, round(second.get_x() - first.get_x() - first.get_width()))
                for button in buttons:
                    self.assertTrue(button.get_child().get_wrap())
                    button.emit('clicked')
                self.assertEqual([button.get_label() for button in buttons], calls)
                buttons[1].set_visible(False)
                settle()
                self.assertEqual(2, len(commands.get_layout_manager()._children(commands)))
            finally:
                window.destroy()

    def test_inline_existing_and_later_buttons_fill_slots_in_both_directions(self):
        from gtk_ui.form_style import actions, heading_row
        for commands_first in (False,):
            for direction in (Gtk.TextDirection.LTR, Gtk.TextDirection.RTL):
                commands = actions()
                first = action(commands, 'Назад', lambda: None)
                title = Gtk.Label(label='Деталі рахунків')
                title.set_halign(Gtk.Align.START)
                title.set_xalign(.25)
                row = heading_row(title, commands)
                second = action(commands, 'Повна назва команди', lambda: None)
                second.set_size_request(120, -1)
                commands.set_direction(direction)
                window = Gtk.Window(default_width=760, default_height=300)
                window.set_child(row)
                window.present()
                try:
                    settle()
                    for requested_width in (None, 402, 712, 1200):
                        for hidden in (False, True, False):
                            second.set_visible(not hidden)
                            visible = [first] if hidden else [first, second]
                            minima = [child.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                                      for child in (title, *visible)]
                            minimum = sum(minima) + 16 + 6 * (len(visible) - 1)
                            self.assertEqual(minimum, row.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
                            width = requested_width if requested_width is not None else minimum
                            row.allocate(width, row.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
                            for child, child_minimum in zip((title, *visible), minima):
                                bounds = child.compute_bounds(row)[1]
                                self.assertGreaterEqual(bounds.get_width(), child_minimum)
                                self.assertGreaterEqual(bounds.get_x(), 0)
                                self.assertLessEqual(bounds.get_x() + bounds.get_width(), width)
                            rects = sorted((b.compute_bounds(commands)[1] for b in visible), key=lambda r: r.get_x())
                            for a, b in zip(rects, rects[1:]):
                                self.assertEqual(6, round(b.get_x() - a.get_x() - a.get_width()))
                            title_rect = title.compute_bounds(row)[1]
                            command_rects = [b.compute_bounds(row)[1] for b in visible]
                            if commands_first:
                                gap = title_rect.get_x() - max(r.get_x() + r.get_width() for r in command_rects)
                            else:
                                gap = min(r.get_x() for r in command_rects) - title_rect.get_x() - title_rect.get_width()
                            self.assertEqual(16, round(gap))
                            self.assertEqual(Gtk.Align.FILL, title.get_halign())
                            self.assertEqual(0, title.get_xalign())
                            for button in visible:
                                self.assertEqual(Gtk.Align.FILL, button.get_halign())
                                self.assertEqual(.5, button.get_child().get_xalign())
                finally:
                    window.destroy()

    def test_inline_short_commands_do_not_reserve_unused_slot_budget(self):
        from gtk_ui.form_style import actions, heading_row
        for commands_first in (False,):
            for direction in (Gtk.TextDirection.LTR, Gtk.TextDirection.RTL):
                commands = actions()
                button = action(commands, 'Коротко', lambda: None)
                title = Gtk.Label(label='Повна довга назва заголовка ' * 8)
                row = heading_row(title, commands)
                commands.set_direction(direction)
                window = Gtk.Window(default_width=760)
                window.set_child(row)
                window.present()
                try:
                    settle()
                    natural = button.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
                    width = 2 * natural + 116
                    self.assertGreater(title.measure(Gtk.Orientation.HORIZONTAL, -1)[1] + natural + 16, width)
                    self.assertLess(natural, (width - 16) // 2)
                    row.allocate(width, row.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
                    a = title.compute_bounds(row)[1]
                    b = button.compute_bounds(row)[1]
                    gap = a.get_x() - b.get_x() - b.get_width() if commands_first else b.get_x() - a.get_x() - a.get_width()
                    self.assertEqual(16, round(gap))
                    self.assertEqual(natural, round(b.get_width()))
                finally:
                    window.destroy()

    def test_short_actions_share_a_row(self):
        page = FormPage('Actions', modal=True)
        footer = page.add_actions()
        first = action(footer, 'Cancel', lambda: None)
        second = action(footer, 'Save', lambda: None, 'btn-primary')
        window = Gtk.Window(default_width=450)
        try:
            window.set_child(page.widget)
            window.present()
            settle()
            _, a = first.compute_bounds(footer)
            _, b = second.compute_bounds(footer)
            self.assertEqual(a.get_y(), b.get_y())
            self.assertGreater(b.get_x(), a.get_x())
        finally:
            window.destroy()

    def test_dynamic_layout_visibility_removal_rtl_and_wrapping(self):
        from gtk_ui.form_style import actions
        footer = actions()
        first = action(footer, 'Cancel', lambda: None)
        second = action(footer, 'Save', lambda: None, 'btn-primary')
        window = Gtk.Window(default_width=450)
        window.set_child(footer)
        window.present()
        try:
            settle()
            for direction in (Gtk.TextDirection.LTR, Gtk.TextDirection.RTL):
                footer.set_direction(direction)
                for width in (450, 100, 450):
                    footer.allocate(width, footer.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
                    rects = [child.compute_bounds(footer)[1] for child in (first, second)]
                    for rect in rects:
                        self.assertGreater(rect.get_width(), 0)
                        self.assertGreater(rect.get_height(), 0)
                        self.assertGreaterEqual(rect.get_x(), 0)
                        self.assertLessEqual(rect.get_x() + rect.get_width(), width)
                    if width == 450:
                        self.assertEqual(rects[0].get_y(), rects[1].get_y())
                        self.assertEqual(direction == Gtk.TextDirection.LTR, rects[0].get_x() < rects[1].get_x())
                        if direction == Gtk.TextDirection.RTL:
                            self.assertEqual(0, rects[1].get_x())
                        else:
                            self.assertEqual(width, rects[1].get_x() + rects[1].get_width())
                    else:
                        self.assertGreater(rects[1].get_y(), rects[0].get_y())
            first.set_visible(False)
            self.assertEqual(second.measure(Gtk.Orientation.HORIZONTAL, -1)[1], footer.measure(Gtk.Orientation.HORIZONTAL, -1)[1])
            first.set_visible(True)
            second.set_label('A much longer localized action label that must wrap safely')
            footer.allocate(100, footer.measure(Gtk.Orientation.VERTICAL, 100)[1], -1, None)
            self.assertGreater(second.get_child().get_height(), 0)
            footer.remove(first)
            footer.remove(second)
            self.assertEqual((0, 0), footer.measure(Gtk.Orientation.HORIZONTAL, -1)[:2])
            self.assertEqual((0, 0), footer.get_layout_manager().measure(footer, Gtk.Orientation.VERTICAL, 100)[:2])
        finally:
            window.destroy()

    def test_rendered_palette_geometry_and_corners_survive_gray_aliases(self):
        import io
        import os
        import subprocess

        from gi.repository import Adw, Gdk
        from PIL import Image

        from gtk_ui.styles import install_application_styles
        display = Gdk.Display.get_default()
        provider = install_application_styles(display)
        self.assertIs(provider, install_application_styles(display))
        errors = []
        provider.connect('parsing-error', lambda _provider, _section, error: errors.append(str(error)))
        gray = Gtk.CssProvider()
        gray.load_from_string(''.join('@define-color ' + name + ' #777777;'
                                     for name in ('theme_selected_bg_color', 'theme_selected_fg_color',
                                                  'accent_color', 'accent_bg_color', 'error_color',
                                                  'destructive_color', 'destructive_bg_color')))
        Gtk.StyleContext.add_provider_for_display(display, gray, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        manager = Adw.StyleManager.get_for_display(display)
        original = manager.get_color_scheme()
        window = Gtk.Window(default_width=450, default_height=500)
        page = FormPage('Synthetic semantic actions', modal=True)
        window.set_child(page.widget)
        footer = page.add_actions()
        native = action(footer, 'Equal', lambda: None, 'btn-primary')
        plain = Gtk.Button(label='Equal')
        plain.add_css_class('btn-primary')
        footer.append(plain)
        role_pairs = [(native, plain)]
        for role in ('secondary', 'danger', 'warning', 'success'):
            area = page.add_actions()
            marked = action(area, 'Equal', lambda: None, 'btn-' + role)
            bare = Gtk.Button(label='Equal')
            bare.add_css_class('btn-' + role)
            area.append(bare)
            role_pairs.append((marked, bare))
        error = feedback()
        page.body.append(error)
        error.set_text('Synthetic error')
        warning = Gtk.Label(label='Synthetic warning')
        warning.add_css_class('reminder-banner')
        page.body.append(warning)
        try:
            for scheme, expected_error in ((Adw.ColorScheme.FORCE_LIGHT, (148, 63, 70)),
                                           (Adw.ColorScheme.FORCE_DARK, (240, 180, 184))):
                manager.set_color_scheme(scheme)
                window.present()
                settle()
                role_pixels = {'warning': {}}
                for state in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.BACKDROP,
                              Gtk.StateFlags.PRELIGHT, Gtk.StateFlags.ACTIVE,
                              Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE,
                              Gtk.StateFlags.INSENSITIVE):
                    for node in tuple(button for pair in role_pairs for button in pair):
                        node.set_state_flags(state, True)
                    settle()
                    settle()
                    raw = subprocess.check_output(['import', '-window', str(window_xid(window)), 'png:-'])
                    image = Image.open(io.BytesIO(raw)).convert('RGB')
                    for pair in role_pairs:
                        samples = []
                        for button in pair:
                            _, rect = button.compute_bounds(window)
                            x, y, width, height = map(round, (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
                            interior = image.getpixel((x + width // 2, y + 5))
                            corner = image.getpixel((x, y))
                            for role, pixels in role_pixels.items():
                                if button.has_css_class('btn-' + role):
                                    pixels[state] = interior
                            if button.has_css_class('btn-primary') and state in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.BACKDROP):
                                self.assertEqual((82, 118, 155) if scheme == Adw.ColorScheme.FORCE_LIGHT else (70, 103, 137), interior)
                            if button.has_css_class('btn-secondary') and state in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.BACKDROP):
                                expected = (237, 240, 243) if scheme == Adw.ColorScheme.FORCE_LIGHT else (48, 57, 68)
                                self.assertEqual(expected, interior)
                            self.assertNotEqual(interior, corner)
                            foreground = button.get_color().to_string()
                            samples.append((height, button.get_child().get_height(), interior, corner, foreground))
                        self.assertEqual(samples[0], samples[1])
                    color = error.get_color()
                    self.assertEqual(expected_error, tuple(round(channel * 255) for channel in (color.red, color.green, color.blue)))
                    amber = warning.get_color()
                    self.assertGreater(amber.red, amber.blue)
                    artifact = os.environ.get('GTK_FORM_RENDER_DIR')
                    if artifact:
                        image.save(artifact + '/c7-palette-' + str(int(scheme)) + '-' + str(int(state)) + '.png')
                for role, pixels in role_pixels.items():
                    with self.subTest(scheme=scheme, role=role):
                        normal = pixels[Gtk.StateFlags.NORMAL]
                        hover = pixels[Gtk.StateFlags.PRELIGHT]
                        active = pixels[Gtk.StateFlags.ACTIVE]
                        self.assertTrue(all(a > b for a, b in zip(normal, hover)))
                        self.assertTrue(all(a > b for a, b in zip(hover, active)))
                        self.assertEqual(normal, pixels[Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE])
            self.assertEqual([], errors)
        finally:
            window.destroy()
            manager.set_color_scheme(original)
            Gtk.StyleContext.remove_provider_for_display(display, gray)

    def test_button_and_input_roles_render_in_both_themes(self):
        import io
        import json
        import os
        import subprocess

        from gi.repository import Adw, Gdk
        from PIL import Image

        from gtk_ui.styles import install_application_styles

        display = Gdk.Display.get_default()
        install_application_styles(display)
        gray = Gtk.CssProvider()
        gray.load_from_string(''.join('@define-color ' + name + ' #777777;'
                                     for name in ('theme_bg_color', 'theme_selected_bg_color',
                                                  'theme_selected_fg_color', 'accent_color',
                                                  'accent_bg_color', 'error_color',
                                                  'destructive_color', 'destructive_bg_color')))
        Gtk.StyleContext.add_provider_for_display(display, gray, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        manager = Adw.StyleManager.get_for_display(display)
        original = manager.get_color_scheme()
        window = Gtk.Window(default_width=450, default_height=500)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.add_css_class('household-shell')
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)
        window.set_child(box)
        secondary = Gtk.Button(label='Neutral')
        secondary.add_css_class('btn-secondary')
        box.append(secondary)
        dropdown = Gtk.DropDown.new_from_strings(['Neutral'])
        box.append(dropdown)
        workspace = Gtk.DropDown.new_from_strings(['Neutral'])
        workspace.add_css_class('workspace-selector')
        box.append(workspace)
        page = FormPage('Classic')
        page.widget.set_vexpand(True)
        entry = entry_row(page.add_section(), 'Persistent caption', 'Neutral')
        box.append(page.widget)
        controls = (secondary, dropdown.get_first_child(), workspace.get_first_child(), entry)
        observations = []
        try:
            for scheme, input_fill, ink, line, secondary_fill, secondary_ink, accent in (
                (Adw.ColorScheme.FORCE_LIGHT, (255, 255, 255), (41, 53, 67), (201, 209, 218),
                 (237, 240, 243), (75, 85, 99), (82, 118, 155)),
                (Adw.ColorScheme.FORCE_DARK, (32, 39, 49), (225, 230, 237), (70, 83, 99),
                 (48, 57, 68), (207, 214, 223), (139, 174, 208)),
            ):
                manager.set_color_scheme(scheme)
                window.present()
                settle()
                for state in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.BACKDROP,
                              Gtk.StateFlags.FOCUSED | Gtk.StateFlags.FOCUS_VISIBLE):
                    for control in controls:
                        control.set_state_flags(state, True)
                    if state & Gtk.StateFlags.FOCUS_VISIBLE:
                        entry.grab_focus()
                    settle()
                    raw = subprocess.check_output(['import', '-window', str(window_xid(window)), 'png:-'])
                    image = Image.open(io.BytesIO(raw)).convert('RGB')
                    for role, control in zip(('secondary', 'dropdown', 'workspace', 'entry'), controls):
                        _, rect = control.compute_bounds(window)
                        x, y, width, height = map(round, (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
                        fill = image.getpixel((x + width // 2, y + 6))
                        color = control.get_color()
                        text = tuple(round(channel * 255) for channel in (color.red, color.green, color.blue))
                        self.assertEqual(secondary_fill if role == 'secondary' else input_fill, fill, (role, state))
                        self.assertEqual(secondary_ink if role == 'secondary' else ink, text, (role, state))
                        if role != 'secondary':
                            edges = [image.getpixel((x + width // 2, y + dy)) for dy in range(5)]
                            expected = accent if state & Gtk.StateFlags.FOCUS_VISIBLE else line
                            self.assertTrue(any(all(abs(a - b) <= 2 for a, b in zip(pixel, expected))
                                                for pixel in edges), (role, state, expected, edges))
                        observations.append(dict(scheme=int(scheme), state=int(state), role=role,
                                                 background=fill, foreground=text, height=height))
                    artifact = os.environ.get('GTK_FORM_RENDER_DIR')
                    if artifact:
                        image.save(artifact + '/c12-neutral-' + str(int(scheme)) + '-' + str(int(state)) + '.png')
            artifact = os.environ.get('GTK_FORM_RENDER_DIR')
            if artifact:
                with open(artifact + '/c12-neutral.json', 'w') as stream:
                    json.dump(observations, stream, indent=2)
        finally:
            window.destroy()
            manager.set_color_scheme(original)
            Gtk.StyleContext.remove_provider_for_display(display, gray)

    def test_modal_initial_size_respects_late_outer_parent(self):
        from gtk_ui.dialogs import ModalWindow

        shell = Gtk.Window(default_width=1024, default_height=420)
        nested = Gtk.Window(transient_for=shell, default_width=320, default_height=160)
        window = ModalWindow('Перевірка розміру')
        try:
            shell.present()
            nested.present()
            settle()
            window.set_transient_for(nested)
            page = FormPage('Довга форма', modal=True)
            group = page.add_section('Поля')
            for number in range(24):
                entry_row(group, str(number), '')
            window.get_content_area().append(page.widget)
            window.present()
            settle()
            self.assertLessEqual(window.get_height(), shell.get_height() - 48)
            self.assertGreater(window.get_height(), nested.get_height())
            self.assertGreater(page.widget.get_vadjustment().get_upper(), page.widget.get_height())
        finally:
            window.destroy()
            nested.destroy()
            shell.destroy()

    def test_modal_natural_height_cap_and_shrink_scroll(self):
        from tests.gtk_form_standardization_conformance import initial_modal_geometry
        for count in (1, 24):
            page = FormPage('Розмір модальної форми', modal=True)
            group = page.add_section('Поля')
            entries = [entry_row(group, str(number), ' 123,45 ') for number in range(count)]
            footer = page.add_actions()
            cancel = action(footer, 'Скасувати', lambda: None)
            save = action(footer, 'Зберегти', lambda: None, 'btn-primary')
            from gtk_ui.dialogs import ModalWindow
            window = ModalWindow('Перевірка розміру')
            try:
                window.get_content_area().append(page.widget)
                window.present()
                settle()
                initial_modal_geometry(self, window)
                self.assertEqual(-1, page.widget.get_min_content_height())
                if count > 1:
                    self.assertEqual(652, page.widget.get_height())
                    window.set_default_size(450, 300)
                    settle()
                    self.assertLess(page.widget.get_height(), 652)
                    adjustment = page.widget.get_vadjustment()
                    self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
                    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                    settle()
                    for button in (cancel, save):
                        ok, rect = button.compute_bounds(page.widget)
                        self.assertTrue(ok)
                        self.assertGreaterEqual(rect.get_y(), -2)
                        self.assertLessEqual(rect.get_y() + rect.get_height(), page.widget.get_height() + 2)
                self.assertEqual([' 123,45 '] * count, [entry.get_text() for entry in entries])
            finally:
                window.destroy()

    def test_partial_readings_modal_opens_at_visible_form_height(self):
        from unittest.mock import Mock, patch

        from application.desktop.contract import (
            DecimalField,
            PeriodForm,
            PeriodFormMode,
            UtilityFieldGroup,
        )
        from gtk_ui.actions import GtkEntryForms
        from gtk_ui.dialogs import ModalWindow
        from presentation.entry_forms import (
            NEW_READINGS_CAPTION,
            SAVED_READINGS_CAPTION,
        )
        from tests.gtk_form_standardization_conformance import descendants

        saved = PeriodForm('2026-12', PeriodFormMode.AMEND, ())
        pending = PeriodForm('2026-12', PeriodFormMode.CREATE, (
            UtilityFieldGroup('water', 'Вода', (
                DecimalField('water', 'Показник', 'м³', None, False, True),
            ), True),
        ))
        workflows = Mock()
        workflows.period_form.side_effect = (saved, pending)
        flows = GtkEntryForms(
            parent=lambda: None, effects=Mock(), workflows=lambda: workflows,
            refresh=Mock(), validate_context=Mock(), show_error=Mock(),
        )
        window = ModalWindow('Зареєструвати показники')
        self.addCleanup(window.destroy)
        with patch.object(flows, 'form_window', return_value=window):
            flows.open_readings()
        settle()
        scroll = next(node for node in descendants(window)
                      if isinstance(node, Gtk.ScrolledWindow) and node.get_mapped())
        viewport = scroll.get_child()
        natural_height = viewport.measure(Gtk.Orientation.VERTICAL, viewport.get_width())[1]
        self.assertAlmostEqual(natural_height, scroll.get_height(), delta=2)

        for caption in (SAVED_READINGS_CAPTION, NEW_READINGS_CAPTION, SAVED_READINGS_CAPTION):
            button = next(node for node in descendants(window)
                          if isinstance(node, Gtk.Button) and node.get_label() == caption)
            self.assertTrue(button.get_mapped())
            button.emit('clicked')
            settle()

    def test_retained_editor_wraps_complete_reason_within_parent(self):
        import os
        import subprocess

        from gtk_ui.controls import label
        from gtk_ui.views import GtkEditor

        for width, height in ((1024, 700), (1200, 800)):
            for reason in ('Уточнення суми за попередній період', 'Причина' * 500):
                with self.subTest(shell_width=width, reason_length=len(reason)):
                    shell = Gtk.Window(default_width=width, default_height=height)
                    editor = GtkEditor('Деталі операції', lambda: None, parent=shell)
                    message = label(reason)
                    editor.box.append(message)
                    try:
                        shell.present()
                        settle()
                        editor.window.present()
                        settle()
                        self.assertLessEqual(editor.window.get_width(), shell.get_width() - 48)
                        self.assertLessEqual(editor.window.get_width(), 760)
                        self.assertEqual(editor.window.get_width() - 40, editor.page.body.get_width())
                        self.assertLessEqual(editor.window.get_height(), shell.get_height() - 48)
                        layout = message.get_layout()
                        self.assertEqual(reason, layout.get_text())
                        self.assertFalse(layout.is_ellipsized())
                        layout_width, layout_height = layout.get_pixel_size()
                        self.assertLessEqual(layout_width, message.get_width())
                        self.assertLessEqual(layout_height, message.get_height())

                        viewport = editor.page.widget
                        adjustment = viewport.get_vadjustment()
                        overflow = adjustment.get_upper() - adjustment.get_page_size()
                        if len(reason) > width:
                            self.assertGreater(overflow, 0)
                        artifact = os.environ.get('GTK_FORM_RENDER_DIR')
                        if artifact:
                            path = f'{artifact}/retained-reason-{width}-{len(reason)}.png'
                            subprocess.run(['import', '-window', str(window_xid(editor.window)), path], check=True)
                        adjustment.set_value(overflow)
                        settle()
                        close = editor.actions.get_first_child()
                        ok, bounds = close.compute_bounds(viewport)
                        self.assertTrue(ok)
                        self.assertGreaterEqual(bounds.get_y(), 0)
                        self.assertLessEqual(bounds.get_y() + bounds.get_height(), viewport.get_height())
                    finally:
                        editor.window.destroy()
                        shell.destroy()

    def test_feedback_repeated_reveal_focus_and_lifecycle(self):
        from gi.repository import Gdk

        from gtk_ui.styles import install_application_styles
        install_application_styles(Gdk.Display.get_default())
        page = FormPage('Перевірка')
        error = feedback()
        page.body.append(error)
        group = page.add_section('Поля')
        entry = entry_row(group, 'Збережений текст', ' 123,45 ')
        for number in range(25):
            entry_row(group, str(number), number)
        window = Gtk.Window(default_width=450, default_height=300)
        try:
            window.set_child(page.widget)
            window.present()
            settle()
            for _ in range(2):
                adjustment = page.widget.get_vadjustment()
                adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                show_error(error, 'Перевірте введені дані')
                settle()
                ok, rect = error.compute_bounds(page.widget)
                self.assertTrue(ok)
                self.assertGreater(error.get_height(), 0)
                self.assertGreaterEqual(rect.get_y(), 0)
                self.assertLessEqual(rect.get_y() + rect.get_height(), page.widget.get_height())
                self.assertIs(window.get_focus(), error)
                self.assertEqual(Gtk.AccessibleRole.ALERT, error.get_accessible_role())
                label = error.get_first_child()
                self.assertIsInstance(label, Gtk.Label)
                self.assertFalse(label.get_selectable())
                self.assertFalse(label.get_focusable())
                self.assertEqual((False, 0, 0), label.get_selection_bounds())
                self.assertTrue(Gtk.test_accessible_has_property(error, Gtk.AccessibleProperty.LABEL))
                self.assertIsNone(getattr(error, '_form_reveal', None))
                self.assertEqual(' 123,45 ', entry.get_text())
                import os
                artifact = os.environ.get('GTK_FORM_RENDER_DIR')
                if artifact:
                    import subprocess

                    subprocess.run(['import', '-window', str(window_xid(window)),
                                    artifact + '/c12-focused-alert.png'], check=True)
            show_error(error, 'Інша помилка')
            first = error._form_reveal
            show_error(error, 'Інша помилка')
            self.assertNotEqual(first, error._form_reveal)
            error.set_visible(False)
            self.assertIsNone(error._form_reveal)
            show_error(error, 'Помилка')
            window.set_child(None)
            self.assertIsNone(error._form_reveal)
        finally:
            window.destroy()

class GtkSharedHeadingRegressionTests(unittest.TestCase):
    def test_breadcrumb_parent_and_separator_render_with_less_contrast_in_both_themes(self):
        import io
        import subprocess

        from gi.repository import Adw, Gdk
        from PIL import Image

        from gtk_ui.styles import install_application_styles
        from tests.gtk_layout_polish_conformance import image_colors

        display = Gdk.Display.get_default()
        install_application_styles(display)
        manager = Adw.StyleManager.get_for_display(display)
        original = manager.get_color_scheme()
        parent, current = 'Тарифи', 'Тариф > <Назва> & тариф'
        page = FormPage(current, parent_title=parent)
        heading = page.header.get_first_child().get_first_child()
        window = Gtk.Window(default_width=610, default_height=220)
        window.set_child(page.widget)
        try:
            window.present()
            self.assertEqual(f'{parent} > {current}', heading.get_text())
            assert_muted_breadcrumb(self, heading, parent)
            tail = len(f'{parent} > '.encode())
            for scheme, ink in ((Adw.ColorScheme.FORCE_LIGHT, (41, 53, 67)),
                                (Adw.ColorScheme.FORCE_DARK, (225, 230, 237))):
                with self.subTest(scheme=scheme):
                    manager.set_color_scheme(scheme)
                    settle()
                    raw = subprocess.check_output([
                        'import', '-window', str(window_xid(window)), 'png:-',
                    ])
                    image = Image.open(io.BytesIO(raw)).convert('RGB')
                    backdrop = image.getpixel((10, 90))
                    _, rect = heading.compute_bounds(window)
                    offset_x, offset_y = heading.get_layout_offsets()
                    layout = heading.get_layout()
                    x = round(rect.get_x()) + offset_x
                    y = round(rect.get_y()) + offset_y

                    def contrast(start, end):
                        left = round(layout.index_to_pos(start).x / Pango.SCALE)
                        right = round(layout.index_to_pos(end).x / Pango.SCALE)
                        pixels = image.crop((x + left, y, x + right, y + layout.get_pixel_size()[1]))
                        return max(sum(abs(a - b) for a, b in zip(pixel, backdrop)) for pixel in image_colors(pixels))

                    separator = len(f'{parent} '.encode())
                    active = contrast(tail, len(heading.get_text().encode()))
                    expected_active = sum(abs(a - b) for a, b in zip(ink, backdrop))
                    self.assertAlmostEqual(expected_active, active, delta=4)
                    for muted in (contrast(0, separator), contrast(separator, tail)):
                        self.assertGreater(muted, 0)
                        self.assertLess(muted, active * 0.85)
        finally:
            window.destroy()
            manager.set_color_scheme(original)

    def test_absent_hidden_added_and_removed_actions_have_no_empty_gap(self):
        from gtk_ui.form_style import actions, heading_row
        for commands in (None, actions()):
            title = Gtk.Label(label='Synthetic > title')
            row = heading_row(title, commands)
            self.assertEqual('Synthetic > title', title.get_text())
            self.assertIsNone(title.get_attributes())
            window = Gtk.Window(default_width=450)
            window.set_child(row)
            window.present()
            try:
                settle()
                self.assertEqual(title.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], row.measure(Gtk.Orientation.HORIZONTAL, -1)[:2])
                self.assertEqual(0, title.compute_bounds(row)[1].get_x())
                if commands is not None:
                    button = action(commands, 'Synthetic action', lambda: None)
                    settle()
                    self.assertEqual(450, round(button.compute_bounds(row)[1].get_x() + button.compute_bounds(row)[1].get_width()))
                    button.set_visible(False)
                    settle()
                    self.assertEqual(title.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], row.measure(Gtk.Orientation.HORIZONTAL, -1)[:2])
                    commands.remove(button)
                    settle()
                    self.assertFalse(commands.get_visible())
            finally:
                window.destroy()
