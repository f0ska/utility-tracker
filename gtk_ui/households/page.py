"""Shared page and retained editor controls."""
# pyright: reportMissingImports=false
from collections.abc import Callable

from gi.repository import Gtk

from application.desktop.contract import ValidationError
from application.desktop.interfaces import DesktopWorkflows
from gtk_ui.controls import KeyDropDown, button, label
from gtk_ui.dialogs import ModalWindow
from gtk_ui.form_style import (
    FormPage,
    actions,
    card_header,
    choice_row,
    details_table,
    entry_row,
    feedback,
    heading_row,
    padded,
    show_error,
)

from .meter_labels import meter_error_message


def has_selected_household(workflows) -> bool:
    context = getattr(workflows, 'context', None)
    return context is not None and context.household_id is not None


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


def details_section(container, title, headers, rows, empty_message, *, expanding_columns=()):
    container.append(card_header(title))
    if rows:
        container.append(details_table(headers, rows, expanding_columns=expanding_columns))
    else:
        container.append(label(empty_message))


class HouseholdEditor:
    """Retained forms own their commands even if the shell selection changes."""
    def __init__(self, title: str, on_success: Callable[[], None], parent=None, *, footer_close=True):
        self.window = ModalWindow(title=title, transient_for=parent)
        getattr(self.window, 'set_default_size')(620, 500)
        self.page = FormPage(title, modal=True)
        self.window.set_child(self.page.widget)
        self.box = self.page.body
        self.entries = {}
        self.field_controls = {}
        self.choices = {}
        self.error = feedback()
        self.box.append(self.error)
        fields = self.page.add_section()
        self.box = fields
        self.on_success = on_success
        self.save = None
        self.actions = self.page.add_actions()
        if footer_close:
            button(self.actions, "Закрити", self.window.destroy)
        else:
            self.actions.set_visible(False)

    def entry(self, key, caption, initial: object = '', *, group=None, field_key=None):
        entry = entry_row(self.box if group is None else group, caption, initial)
        self.entries[key] = entry
        if field_key is not None:
            self.field_controls[field_key] = entry
        return entry

    def choice(self, key, caption, items, selected=None, *, group=None):
        control = KeyDropDown()
        control.replace_choices(items, selected)
        choice_row(self.box if group is None else group, caption, control,
                   f'Немає доступних варіантів: {caption.lower()}')
        self.choices[key] = control
        return control

    def text(self, key):
        return self.entries[key].get_text()

    def key(self, key):
        value = self.choices[key].get_selected_key()
        if value is None:
            raise ValueError('Спочатку додайте необхідні дані для вибору')
        return value

    def action(self, caption, callback, *, close=True, style=None):
        def submit():
            try:
                callback()
            except ValidationError as error:
                problem = next((problem for problem in error.fields
                                if problem.field in self.field_controls), None)
                focus = self.field_controls[problem.field] if problem is not None else None
                message = str(error)
                if problem is not None and problem.field in ('payment.custom_amount', 'balance_adjustment.amount'):
                    message = problem.message
                show_error(self.error, message, focus=focus)
                return
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                show_error(self.error, meter_error_message(error) or 'Оберіть необхідні дані перед продовженням')
                return
            self.error.set_text('')
            if close:
                self.on_success()
                self.window.destroy()
        self.actions.set_visible(True)
        control = button(self.actions, caption, submit, style or ('btn-primary' if close else 'btn-secondary'))
        self.save = control
        return control


class _OpenContent(Gtk.Box):
    """Only visible page feedback or identity participates in page spacing."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._visibility_handlers = {}
        self.set_visible(False)

    def _sync_visibility(self, *_args):
        child = self.get_first_child()
        visible = False
        while child is not None:
            visible = visible or child.get_visible()
            child = child.get_next_sibling()
        self.set_visible(visible)

    def append(self, child):
        super().append(child)
        self._visibility_handlers[child] = child.connect('notify::visible', self._sync_visibility)
        self._sync_visibility()

    def remove(self, child):
        child.disconnect(self._visibility_handlers.pop(child))
        super().remove(child)
        self._sync_visibility()


class HouseholdPage:
    footer_close = True

    def __init__(self, workflows: DesktopWorkflows, on_success: Callable[[], None], *, scrollable=True):
        self.workflows = workflows
        self.on_success = on_success
        self.box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 24 if scrollable else 0)
        if scrollable:
            self.widget = Gtk.ScrolledWindow()
            self.widget.set_child(self.box)
        else:
            self.widget = self.box
        self.box.set_spacing(24 if scrollable else 10)
        self.dialogs = []
        self.controls = {}

    def editor(self, title):
        editor = HouseholdEditor(title, self.changed, footer_close=self.footer_close)
        root = self.box.get_root()
        if isinstance(root, Gtk.Window):
            getattr(editor.window, 'set_transient_for')(root)
        self.dialogs.append(editor)
        return editor

    def changed(self):
        self.refresh()
        self.on_success()

    def invoke(self, callback):
        try:
            editor = callback()
            self.error.set_text('')
            if editor is not None:
                editor.window.present()
        except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
            show_error(self.error, meter_error_message(error) or 'Оберіть необхідні дані перед продовженням')

    def add(self, key, caption, callback, *, style='btn-secondary', menu=None):
        def invoke():
            self.invoke(callback)

        if menu is not None:
            self.controls[key] = menu.add_action(caption, invoke, destructive=style == 'btn-danger')
            return
        container = self.content
        if container not in self._action_areas:
            area = actions()
            if isinstance(container, Gtk.Box):
                area.set_margin_top(0)
            container.append(area)
            self._action_areas[container] = area
        self.controls[key] = button(self._action_areas[container], caption, invoke, style)

    def start(self, title, *, parent_title=None):
        clear(self.box)
        self.controls = {}
        self._action_areas = {}
        heading = label(title)
        heading.add_css_class('settings-section-title')
        self.content = _OpenContent()
        self._header_commands = actions()
        self._header_commands.inline = True
        self.box.append(heading_row(heading, self._header_commands, parent_title=parent_title))
        self._action_areas[self.content] = self._header_commands
        self.box.append(self.content)
        self.error = feedback()
        self.content.append(self.error)

    def refresh(self):
        self.start('Оселя')
