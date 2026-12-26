from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from gtk_ui.form_style import FormPage, action
from gtk_ui.shell_effects import is_dismissed


class ModalWindow(Gtk.Window):
    """Size modal content and retain the native vertical scroll viewport."""

    def __init__(self, title, transient_for=None, modal=True):
        super().__init__(title=title, transient_for=transient_for, modal=modal)
        self.add_css_class("app-modal")
        self.set_destroy_with_parent(True)

        self._content_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(self._content_area)
        self._views = []

        key_controller = Gtk.EventControllerKey()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

    def present(self):
        # A mapped resize can shift a managed window by its decoration extents.
        if not self.get_visible():
            self._fit_opening()
        super().present()

    def _parent_bounds(self):
        parent = self.get_transient_for()
        while parent is not None and parent.get_transient_for() is not None:
            parent = parent.get_transient_for()
        if parent is not None and parent.get_width() > 1 and parent.get_height() > 1:
            return max(1, parent.get_width() - 48), max(1, parent.get_height() - 48)
        return 976, 652  # Minimum shell geometry minus the two 24px margins.

    def _find_scroller(self, widget):
        if isinstance(widget, Gtk.ScrolledWindow):
            return widget
        child = widget.get_first_child()
        while child is not None:
            if (scroll := self._find_scroller(child)) is not None:
                return scroll
            child = child.get_next_sibling()
        return None

    def _fit_opening(self):
        root = self.get_child()
        scroll = self._find_scroller(root)
        if scroll is None:
            self.set_child(None)
            scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            )
            scroll.set_child(root)
            self.set_child(scroll)
            root = scroll
        scroll.set_propagate_natural_width(True)
        max_width, max_height = self._parent_bounds()
        minimum_width, natural_width, _, _ = root.measure(Gtk.Orientation.HORIZONTAL, -1)
        soft_minimum = 360 if scroll.has_css_class("feature-form") else 1
        width = min(max_width, max(soft_minimum, natural_width))
        # Include fixed headings and margins in the height-for-width request,
        # then let the viewport allocate below that request when necessary.
        scroll.set_propagate_natural_height(True)
        # GTK enforces the minimum allocation even if a tiny parent cannot fit it.
        height = root.measure(Gtk.Orientation.VERTICAL, max(width, minimum_width))[1]
        scroll.set_propagate_natural_height(False)
        self.set_default_size(width, min(max_height, height))

    def get_content_area(self):
        return self._content_area

    def add_view(self, view, *, visible=True):
        view.widget.set_visible(visible)
        self._views.append(view)
        self._content_area.append(view.widget)

    def show_view(self, view):
        for other in self._views:
            other.widget.set_visible(False)
        view.widget.set_visible(True)

    def close_form(self):
        self.destroy()

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False


def confirm_action(parent, title, details, label, callback, *, destructive=False):
    """Ask before running callback; the safe answer has the initial focus."""
    window = Gtk.Window(title=title, transient_for=parent, modal=True,
                        destroy_with_parent=True, default_width=560, default_height=280)
    page = FormPage(title, modal=True)
    for text in details:
        detail = Gtk.Label(label=text, xalign=0, wrap=True, margin_top=16)
        detail.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        page.body.append(detail)
    buttons = page.add_actions()
    cancel = action(buttons, "Скасувати", window.destroy)

    def confirm():
        window.destroy()
        callback()

    action(buttons, label, confirm, "btn-danger" if destructive else "btn-primary")
    window.set_child(page.widget)
    window.set_focus(cancel)
    window.present()


class FileRequest:
    """Ask for an existing file, or for the place of a new one. Keep it until it calls back."""

    def __init__(self, parent, title, chosen, failed, *, save_as=None):
        self._chosen = chosen
        self._failed = failed
        self._chooser = None
        try:
            if getattr(Gtk, "FileDialog", None) is None:
                self._open_chooser(parent, title, save_as)
                return
            dialog = Gtk.FileDialog()
            dialog.set_title(title)
            if save_as is None:
                dialog.open(parent, None, lambda dialog, result: self._finish(dialog.open_finish, result))
            else:
                dialog.set_initial_name(save_as)
                dialog.save(parent, None, lambda dialog, result: self._finish(dialog.save_finish, result))
        except (AttributeError, GLib.Error, RuntimeError) as error:
            failed(f"Не вдалося відкрити діалог вибору файлу. {error}")

    def _open_chooser(self, parent, title, save_as):
        """GTK before 4.10 has only this chooser."""
        mode, accept = (
            (Gtk.FileChooserAction.OPEN, "Відкрити") if save_as is None
            else (Gtk.FileChooserAction.SAVE, "Зберегти")
        )
        chooser = Gtk.FileChooserNative.new(title, parent, mode, accept, "Скасувати")
        chooser.set_modal(True)
        if save_as is not None:
            chooser.set_current_name(save_as)
        chooser.connect("response", self._respond)
        self._chooser = chooser
        chooser.show()

    def _respond(self, chooser, response):
        try:
            file = chooser.get_file() if response == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
            self._chooser = None
        if response == Gtk.ResponseType.ACCEPT:
            self._use(file)

    def _finish(self, finish, result):
        try:
            file = finish(result)
        except GLib.Error as error:
            if not is_dismissed(error):
                self._failed(f"Не вдалося вибрати файл. {error.message}")
            return
        self._use(file)

    def _use(self, file):
        path = file.get_path() if file is not None else None
        if path is None:
            self._failed("Виберіть локальний файл.")
        else:
            self._chosen(Path(path))


def open_in_browser(url):
    """Open a page in the browser; return whether that was possible."""
    try:
        return Gio.AppInfo.launch_default_for_uri(url, None)
    except GLib.Error:
        return False
