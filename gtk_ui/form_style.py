"""Shared GTK presentation; callers retain commands and navigation ownership."""
import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GObject, Graphene, Gsk, Gtk, Pango

Adw.init()


class FormPage:
    """Native form composition; adapters own values, callbacks and lifetime."""

    def __init__(self, title, description=None, modal=False, *, heading_actions=None, parent_title=None):
        self.modal = modal
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        padded(self.body, 20 if modal else 24)
        self.body.set_spacing(0)
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        self.header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if title:
            self.header.append(heading_row(heading, heading_actions, parent_title=parent_title))
        self.body.append(self.header)
        if description:
            self.header.append(Gtk.Label(label=description, xalign=0, wrap=True))
        self.widget = Gtk.ScrolledWindow()
        self.widget.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.widget.set_vexpand(True)
        if modal:
            self.widget.set_max_content_height(600)
            self.widget.set_propagate_natural_height(True)
            clamp = Adw.Clamp(maximum_size=760, tightening_threshold=560)
            clamp.set_child(self.body)
            self.widget.set_child(clamp)
        else:
            self.widget.set_child(self.body)
        self.widget.add_css_class('feature-form')

    def add_section(self, title=None, description=None):
        group = section(title, description, card=not self.modal)
        self._append(group)
        return group

    def add_actions(self):
        area = actions()
        self.body.append(area)
        return area

    def _append(self, child):
        child.set_margin_top(24)
        self.body.append(child)


class _ActionLayout(Gtk.LayoutManager):
    """One deterministic height-for-width policy for measurement and allocation."""

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _children(self, widget):
        child = widget.get_first_child()
        children = []
        while child is not None:
            if child.should_layout():
                children.append(child)
            child = child.get_next_sibling()
        return children

    def _placement(self, widget, width):
        children = self._children(widget)
        widths = [child.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for child in children]
        natural = sum(widths) + max(0, len(children) - 1) * 6
        width = natural if width < 0 else width
        row = getattr(widget, "inline", False) or natural <= width
        if getattr(widget, "inline", False) and natural > width:
            widths = [max(1, (width - max(0, len(children) - 1) * 6) // max(1, len(children)))] * len(children)
            natural = sum(widths) + max(0, len(children) - 1) * 6
        heights = [child.measure(Gtk.Orientation.VERTICAL, min(w, width))[1]
                   for child, w in zip(children, widths)]
        height = max(heights, default=0) if row else sum(heights) + max(0, len(children) - 1) * 6
        rtl = widget.get_direction() == Gtk.TextDirection.RTL
        offset = width - natural if row else 0
        y = 0
        placements = []
        for child, w, h in zip(children, widths, heights):
            w = min(w, width)
            if row:
                x = width - offset - w if rtl else offset
                h = height
                offset += w + 6
            else:
                x = 0 if rtl else width - w
            placements.append((child, x, y, w, h))
            if not row:
                y += h + 6
        return height, placements

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [child.measure(orientation, -1) for child in self._children(widget)]
            minimum = max((size[0] for size in sizes), default=0)
            natural = sum(size[1] for size in sizes) + max(0, len(sizes) - 1) * 6
            return minimum, natural, -1, -1
        height, _ = self._placement(widget, for_size)
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        _, placements = self._placement(widget, width)
        for child, x, y, w, h in placements:
            point = Graphene.Point()
            point.init(x, y)
            child.allocate(w, h, -1, Gsk.Transform().translate(point))


class ActionArea(Gtk.Box):
    """Responsive actions preserving GTK child and keyboard order."""

    def __init__(self, *, inline=False):
        super().__init__()
        self.inline = inline
        self.set_layout_manager(_ActionLayout())
        self.set_visible(False)

    def _visibility(self, *_args):
        child = self.get_first_child()
        visible = False
        while child is not None:
            visible = visible or child.get_visible()
            child = child.get_next_sibling()
        self.set_visible(visible)

    def append(self, child):
        super().append(child)
        if self.inline and isinstance(child, Gtk.Button) and isinstance(child.get_child(), Gtk.Label):
            child.set_halign(Gtk.Align.FILL)
            child.get_child().set_wrap(True)
            child.get_child().set_width_chars(1)
            child.get_child().set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            child.get_child().set_ellipsize(Pango.EllipsizeMode.NONE)
        child.connect('notify::visible', self._visibility)
        self._visibility()

    def remove(self, child):
        super().remove(child)
        self._visibility()


def actions():
    area = ActionArea()
    area.set_margin_top(16)
    area.add_css_class('form-actions')
    return area


class _HeadingLayout(Gtk.LayoutManager):
    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def placement(self, widget, width):
        title, area = widget.title, widget.commands
        buttons = area.get_layout_manager()._children(area) if area is not None and area.should_layout() else []
        widths = [button.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for button in buttons]
        command_width = sum(widths) + max(0, len(widths) - 1) * 6
        title_width = title.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        gap = 16 if buttons else 0
        if width < 0:
            width = title_width + command_width + gap
        if buttons and title_width + command_width + gap > width:
            slot = max(1, (width - gap - max(0, len(buttons) - 1) * 6) // (len(buttons) + 1))
            command_width = min(command_width, slot * len(buttons) + max(0, len(buttons) - 1) * 6)
        title_width = max(1, width - command_width - gap)
        th = title.measure(Gtk.Orientation.VERTICAL, title_width)[1]
        ah = area.measure(Gtk.Orientation.VERTICAL, command_width)[1] if buttons and area is not None else 0
        return title_width, command_width, max(th, ah), th, ah, gap

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            _, _, height, _, _, _ = self.placement(widget, -1)
            title = widget.title.measure(orientation, -1)
            commands = widget.commands
            visible = commands is not None and commands.should_layout()
            area = commands.measure(orientation, -1) if visible and commands is not None else (0, 0)
            gap = 16 if visible else 0
            return title[0] + area[0] + gap, title[1] + area[1] + gap, -1, -1
        height = self.placement(widget, for_size)[2]
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        tw, aw, _, th, ah, gap = self.placement(widget, width)
        items = [(widget.title, 0, tw, th), (widget.commands, tw + gap, aw, ah)]
        for child, x, w, h in items:
            if child is not None and child.should_layout():
                point = Graphene.Point()
                point.init(x, (height - h) // 2)
                child.allocate(w, h, -1, Gsk.Transform().translate(point))


class HeadingRow(Gtk.Box):
    def __init__(self, title, commands=None):
        super().__init__()
        self.title, self.commands = title, commands
        if commands is not None:
            commands.inline = True
            child = commands.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button) and isinstance(child.get_child(), Gtk.Label):
                    child.set_halign(Gtk.Align.FILL)
                    child.get_child().set_wrap(True)
                    child.get_child().set_width_chars(1)
                    child.get_child().set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    child.get_child().set_ellipsize(Pango.EllipsizeMode.NONE)
                child = child.get_next_sibling()
            commands.set_margin_top(0)
        title.set_xalign(0)
        for role in ('card-title', 'dashboard-section-title', 'settings-section-title'):
            title.remove_css_class(role)
        title.add_css_class('page-title')
        title.set_halign(Gtk.Align.FILL)
        title.set_wrap(True)
        title.set_width_chars(1)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        title.set_hexpand(True)
        self.append(title)
        if commands is not None:
            self.append(commands)
        self.set_layout_manager(_HeadingLayout())


def heading_row(title, commands=None, *, parent_title=None):
    if parent_title is not None:
        prefix = f'{parent_title} > '
        title.set_text(prefix + title.get_text())
        # Pango indexes spans in UTF-8 bytes. Relative opacity follows the
        # heading ink when the GTK theme changes.
        muted = Pango.attr_foreground_alpha_new(round(0.65 * 65535))
        muted.end_index = len(prefix.encode('utf-8'))
        attributes = Pango.AttrList()
        attributes.insert(muted)
        title.set_attributes(attributes)
    return HeadingRow(title, commands)


def card_header(title, badge=None):
    """Shared card title and optional trailing status, without action ownership."""
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    row.add_css_class('card-header')
    row.set_hexpand(True)
    row.set_halign(Gtk.Align.FILL)
    title = Gtk.Label(label=title, xalign=0) if isinstance(title, str) else title
    title.add_css_class('card-title')
    title.set_xalign(0)
    title.set_hexpand(True)
    title.set_halign(Gtk.Align.FILL)
    for label in (title, badge):
        if label is not None:
            label.set_wrap(True)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_width_chars(1)
            label.set_valign(Gtk.Align.CENTER)
    row.append(title)
    if badge is not None:
        row.append(badge)
    return row


def field_row(group, title, control, *, help_text=None):
    """One field owns its caption, control slot, hint and external rhythm."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.add_css_class('form-field')
    caption = Gtk.Label(label=title, xalign=0, wrap=True, max_width_chars=30)
    caption.set_mnemonic_widget(control)
    control.update_property([Gtk.AccessibleProperty.LABEL], [title])
    box.append(caption)
    box.append(control)
    if help_text:
        hint = Gtk.Label(label=help_text, xalign=0, wrap=True)
        hint.add_css_class('dim-label')
        box.append(hint)
    group.add(box)
    return box


def component_count_spinner():
    """Create the native tariff component count control."""
    control = Gtk.SpinButton.new_with_range(1, 5, 1)
    control.set_numeric(True)
    control.set_value(1)
    guard = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
    guard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    guard.connect('scroll', lambda *_args: True)
    control.add_controller(guard)
    return control


def entry_row(group, title, initial: object='', *, editable=True, help_text=None, lock_reason=None, show_hint=True):
    row = Gtk.Entry()
    row.add_css_class('form-entry')
    row.set_text(str(initial) if initial is not None else '')
    row.set_width_chars(1)
    row.set_max_width_chars(30)
    row.set_sensitive(editable)
    row.set_hexpand(True)
    row.set_tooltip_text(lock_reason or help_text)
    field_row(group, title, row, help_text=(lock_reason or help_text) if show_hint else None)
    return row


def choice_row(group, title, control, empty_text=None, help_text=None):
    slot = choice(control, empty_text or 'Немає доступних варіантів')
    box = field_row(group, title, slot, help_text=help_text)
    box.get_first_child().set_mnemonic_widget(control)
    control.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return control


def padded(box, margin=20):
    for side in ('top', 'bottom', 'start', 'end'):
        getattr(box, f'set_margin_{side}')(margin)
    box.add_css_class('feature-form')
    box.set_spacing(10)
    return box


def details_table(headers, rows, *, numeric_columns=(), expanding_columns=()):
    grid = Gtk.Grid()
    grid.add_css_class('details-grid')
    for row_index, row in enumerate((headers, *rows)):
        for column, value in enumerate(row):
            cell = Gtk.Label(label=value, wrap=True)
            cell.set_xalign(1 if column in numeric_columns else 0)
            cell.set_hexpand(column in expanding_columns)
            cell.set_halign(Gtk.Align.FILL)
            cell.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            cell.add_css_class('details-grid-header' if row_index == 0 else 'details-grid-cell')
            grid.attach(cell, column, row_index, 1, 1)
    return grid


def apply_card_style(widget):
    """The common substantive card surface at every width and embedding."""
    widget.add_css_class('main-content-card')
    widget.set_hexpand(True)
    widget.set_halign(Gtk.Align.FILL)
    return widget


def content_card(*, spacing=16):
    return apply_card_style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing))


class FormSection(Adw.PreferencesGroup):
    """Native headings with explicit content rhythm and append/remove compatibility."""

    def __init__(self):
        super().__init__()
        self.add_css_class('form-section')
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._content.add_css_class('form-section-content')
        Adw.PreferencesGroup.add(self, self._content)

    def _rhythm(self):
        previous = False
        child = self._content.get_first_child()
        while child is not None:
            child.set_margin_top(16 if previous else 0)
            if child.get_visible():
                previous = True
            child = child.get_next_sibling()

    def add(self, child):
        self._content.append(child)
        child.connect('notify::visible', lambda *_: self._rhythm())
        self._rhythm()

    def append(self, child):
        self.add(child)

    def remove(self, child):
        self._content.remove(child)
        self._rhythm()


def section(title=None, description=None, *, card=False):
    group = FormSection()
    if title:
        group.set_title(title)
    if description:
        group.set_description(description)
    if card:
        apply_card_style(group)
    return group


def _cancel_reveal(error):
    pending = getattr(error, '_form_reveal', None)
    if pending is not None:
        error.remove_tick_callback(pending)
        error._form_reveal = None


class FormFeedback(Gtk.Box):
    """Focusable alert surface; its text never offers selection or a caret."""

    def __init__(self):
        super().__init__(focusable=True, accessible_role=Gtk.AccessibleRole.ALERT)
        self._text = Gtk.Label(xalign=0, wrap=True, selectable=False, focusable=False, hexpand=True)
        self.append(self._text)

    def _get_label(self):
        return self._text.get_text()

    def _set_label(self, message):
        self._text.set_text(message)
        self.update_property([Gtk.AccessibleProperty.LABEL], [message])

    label = GObject.Property(type=str, default='', getter=_get_label, setter=_set_label)

    def get_text(self):
        return self.label

    def set_text(self, message):
        self.label = message

    def get_wrap(self):
        return self._text.get_wrap()


def feedback():
    error = FormFeedback()
    error.add_css_class('form-error')
    error.set_visible(False)
    error.connect('notify::label', lambda widget, _param: present_feedback(widget))
    error.connect('notify::visible', lambda widget, _param: None if widget.get_visible() else _cancel_reveal(widget))
    error.connect('unmap', _cancel_reveal)
    error.connect('notify::root', lambda widget, _param: None if widget.get_root() else _cancel_reveal(widget))
    return error


def present_feedback(error, focus=None):
    """Reveal each failure after allocation, retaining only one frame callback."""
    _cancel_reveal(error)
    error.set_visible(bool(error.get_text()))
    if not error.get_text() or not error.get_root():
        return

    def reveal(*_args):
        if not error.get_visible() or not error.get_root():
            error._form_reveal = None
            return False
        if error.get_height() <= 0:
            return True
        (error if focus is None else focus).grab_focus()
        ancestor = error.get_parent()
        while ancestor:
            if isinstance(ancestor, Gtk.ScrolledWindow):
                child = ancestor.get_child()
                if isinstance(child, Gtk.Viewport):
                    child = child.get_child()
                ok, point = error.compute_point(child, Graphene.Point())
                if ok:
                    adjustment = ancestor.get_vadjustment()
                    lower = adjustment.get_lower()
                    upper = max(lower, adjustment.get_upper() - adjustment.get_page_size())
                    inset = min(24, max(0, adjustment.get_page_size() - error.get_height()))
                    adjustment.set_value(max(lower, min(upper, point.y - inset)))
                break
            ancestor = ancestor.get_parent()
        error._form_reveal = None
        return False
    error._form_reveal = error.add_tick_callback(reveal)


def show_error(error, message, *, focus=None):
    error.set_text(message)
    present_feedback(error, focus)


def choice(control, empty_text):
    """Keep the native keyed control intact, including optional blank keys."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    hint = Gtk.Label(label=empty_text, xalign=0, wrap=True)
    hint.add_css_class('dim-label')
    control.add_css_class('feature-choice')
    box.append(control)
    box.append(hint)
    def update(*_args):
        available = control.get_model().get_n_items() > 0
        control.set_visible(available)
        hint.set_visible(not available)
    control.get_model().connect('items-changed', update)
    update()
    return box


def action_button(text, style='btn-secondary'):
    control = Gtk.Button(label=text)
    control.add_css_class(style)
    control.add_css_class("form-native-action")
    if style == 'btn-primary':
        control.add_css_class('suggested-action')
    elif style in ('btn-danger', 'btn-warning'):
        control.add_css_class('destructive-action')
    control.set_halign(Gtk.Align.END)
    return control


def action(box, text, callback, style='btn-secondary'):
    control = action_button(text, style)
    control.get_child().set_wrap(True)
    control.connect('clicked', lambda _button: callback())
    if isinstance(box, Adw.PreferencesGroup):
        box.add(control)
    else:
        box.append(control)
    return control


def acknowledgement_body(message, role, dismiss):
    """Build the message and dismissal action for a shell acknowledgement."""
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    body.set_margin_start(20)
    body.set_margin_end(20)
    body.set_margin_top(20)
    body.set_margin_bottom(20)
    label = Gtk.Label(label=message, wrap=True)
    label.set_halign(Gtk.Align.START)
    label.add_css_class(f'alert-{role}')
    body.append(label)
    footer = actions()
    body.append(footer)
    action(footer, 'OK', dismiss)
    return body
