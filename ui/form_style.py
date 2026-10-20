"""Shared GTK presentation; callers retain commands and navigation ownership."""
from gi.repository import GLib, Graphene, Gtk


def padded(box, margin=20):
    for side in ('top', 'bottom', 'start', 'end'):
        getattr(box, f'set_margin_{side}')(margin)
    box.add_css_class('feature-form')
    box.set_spacing(10)
    return box


def section(title=None):
    box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 16)
    box.add_css_class('settings-section')
    if title:
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        heading.add_css_class('settings-section-title')
        box.append(heading)
    return box


def feedback():
    error = Gtk.Label(xalign=0, wrap=True, focusable=True)
    error.add_css_class('form-error')
    error.set_visible(False)
    error.connect('notify::label', lambda widget, _param: present_feedback(widget))
    return error


def present_feedback(error):
    """Also call after repeated failures: Gtk does not notify unchanged text."""
    error.set_visible(bool(error.get_text()))
    if not error.get_text():
        return

    def reveal():
        if not error.get_root():
            return False
        error.grab_focus()
        ancestor = error.get_parent()
        while ancestor:
            if isinstance(ancestor, Gtk.ScrolledWindow):
                child = ancestor.get_child()
                ok, point = error.compute_point(child, Graphene.Point())
                if ok:
                    adjustment = ancestor.get_vadjustment()
                    adjustment.set_value(max(adjustment.get_lower(), point.y - 24))
                break
            ancestor = ancestor.get_parent()
        return False
    GLib.idle_add(reveal)


def show_error(error, message):
    error.set_text(message)
    present_feedback(error)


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


def action(box, text, callback, style='btn-secondary'):
    control = Gtk.Button(label=text)
    control.add_css_class(style)
    control.set_halign(Gtk.Align.START)
    control.get_child().set_wrap(True)
    control.connect('clicked', lambda _button: callback())
    box.append(control)
    return control
