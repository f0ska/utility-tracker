"""Workspace selection."""
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

from application.desktop.interfaces import DesktopWorkflows
from core.households import HouseholdError
from qt_ui.controls import KeyDropDown

from .page import HouseholdEditor, button, clear, label


class QtHouseholdShell:
    """The household selector of the sidebar."""

    def __init__(
        self, workflows: DesktopWorkflows, on_success: Callable[[], None],
        *, open_create: Callable[[], None] | None = None,
    ):
        self.workflows = workflows
        self.on_success = on_success
        self.open_create = open_create or self.open_creation
        self.widget = QWidget()
        self.box = QVBoxLayout(self.widget)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(0)
        self.dialogs: list[HouseholdEditor] = []
        self.selector: KeyDropDown | None = None

    def refresh(self) -> None:
        clear(self.box)
        separator = QFrame()
        separator.setObjectName("sidebar-separator")
        separator.setFixedHeight(1)
        self.box.addSpacing(5)
        self.box.addWidget(separator)
        self.box.addSpacing(18)
        self.error = label("")
        self.error.setProperty("role", "form-error")
        self.error.hide()
        self.box.addWidget(self.error)
        households = self.workflows.list_households()
        if not households:
            self.selector = None
            add = button(self.box, "Додати оселю", self.open_create)
            add.setProperty("role", "primary")
            return

        selector = self.selector = KeyDropDown()
        selector.setProperty("role", "workspace-selector")
        context = self.workflows.context
        self._selected = context.household_id if context else None
        items: list[tuple[str | None, str]] = [(household.household_id, household.name) for household in households]
        if self._selected is None:
            items.insert(0, (None, "Оберіть оселю"))
        selector.replace_choices(items, self._selected)
        if self._selected is None:
            model = selector.model()
            if isinstance(model, QStandardItemModel):
                model.item(0).setFlags(Qt.ItemFlag.NoItemFlags)
        selector.blockSignals(True)
        selector.insertSeparator(selector.count())
        selector.addItem("Додати оселю")
        selector.blockSignals(False)
        self.creation_index = selector.count() - 1
        self.box.addWidget(selector)
        selector.currentIndexChanged.connect(self.select)

    def select(self, index: int) -> None:
        selector = self.selector
        if selector is None:
            return
        if index == self.creation_index:
            self._restore_selection(selector)
            self.open_create()
            return
        selected = selector.get_selected_key()
        if selected is None or selected == self._selected:
            return
        try:
            self.workflows.select_household(selected)
        except HouseholdError as error:
            self._restore_selection(selector)
            self.error.setText(str(error))
            self.error.show()
            return
        self._selected = selected
        self.on_success()

    def _restore_selection(self, selector: KeyDropDown) -> None:
        selector.blockSignals(True)
        selector.setCurrentIndex(max(0, selector.findData(self._selected)))
        selector.blockSignals(False)

    def open_creation(self) -> HouseholdEditor:
        context = self.workflows.context
        if context is None:
            raise ValueError("Робочий простір недоступний")
        editor = HouseholdEditor("Нова оселя", self._created)
        editor.entry("name", "Назва")
        editor.entry("address", "Адреса")
        editor.action("Створити", lambda: self.workflows.create_household(
            context, editor.text("name"), editor.text("address"),
        ))
        self.dialogs.append(editor)
        editor.window.show()
        return editor

    def _created(self) -> None:
        self.refresh()
        self.on_success()
