"""Shared page and retained editor controls."""
from collections.abc import Callable

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from application.desktop.interfaces import DesktopWorkflows
from qt_ui.controls import KeyDropDown
from qt_ui.form_style import PageTitle, page_layout


def label(text):
    control = QLabel(text)
    control.setWordWrap(True)
    return control


def button(box, caption, callback):
    control = QPushButton(caption)
    control.clicked.connect(lambda _checked=False: callback())
    box.addWidget(control)
    return control


def clear(box):
    while box.count():
        item = box.takeAt(0)
        if widget := item.widget():
            widget.hide()
            widget.setParent(None)


class HouseholdEditor:
    """Retained forms own their commands even if the shell selection changes."""
    def __init__(self, title: str, on_success: Callable[[], None]):
        self.window = QDialog()
        self.window.setWindowTitle(title)
        self.window.resize(620, 500)
        layout = QVBoxLayout(self.window)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        content = QWidget()
        self.box = QVBoxLayout(content)
        scroll.setWidget(content)
        self.entries = {}
        self.choices = {}
        self.error = label('')
        self.box.addWidget(self.error)
        self.on_success = on_success
        self.save = None

    def entry(self, key, caption, initial: object = ''):
        self.box.addWidget(label(caption))
        entry = QLineEdit()
        entry.setText(str(initial))
        self.box.addWidget(entry)
        self.entries[key] = entry
        return entry

    def choice(self, key, caption, items, selected=None):
        self.box.addWidget(label(caption))
        control = KeyDropDown()
        control.replace_choices(items, selected)
        self.box.addWidget(control)
        self.choices[key] = control
        return control

    def text(self, key):
        return self.entries[key].text()

    def key(self, key):
        return self.choices[key].get_selected_key()

    def action(self, caption, callback, *, close=True):
        def submit():
            try:
                callback()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                self.error.setText(str(error))
                return
            self.error.setText('')
            if close:
                self.on_success()
                self.window.accept()
        control = button(self.box, caption, submit)
        self.save = control
        return control


class HouseholdPage:
    def __init__(self, workflows: DesktopWorkflows, on_success: Callable[[], None]):
        self.workflows = workflows
        self.on_success = on_success
        self.widget = QScrollArea()
        self.widget.setWidgetResizable(True)
        content = QWidget()
        self.box = page_layout(content)
        self.widget.setWidget(content)
        self.dialogs = []
        self.controls = {}

    def editor(self, title):
        editor = HouseholdEditor(title, self.changed)
        self.dialogs.append(editor)
        return editor

    def changed(self):
        self.refresh()
        self.on_success()

    def add(self, key, caption, callback):
        def invoke():
            try:
                editor = callback()
                if editor is not None:
                    editor.window.show()
            except (ValueError, ArithmeticError, TypeError, StopIteration, IndexError) as error:
                self.error.setText(str(error))
        self.controls[key] = button(self.box, caption, invoke)

    def start(self, title):
        clear(self.box)
        self.controls = {}
        self.box.addWidget(PageTitle(title))
        self.error = label('')
        self.box.addWidget(self.error)

    def refresh(self):
        self.start('Оселя')
