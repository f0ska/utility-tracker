"""Workspace selection."""


from core.households import HouseholdError

from .page import HouseholdPage, KeyDropDown, label


class QtHouseholdShell(HouseholdPage):
    def refresh(self):
        self.start('Робочий простір')
        self.selector = KeyDropDown()
        context = self.workflows.context
        selected = context.household_id if context else None
        self.selector.replace_choices([(h.household_id, h.name) for h in self.workflows.list_households()], selected)
        if selected is None:
            self.selector.setPlaceholderText('Оберіть оселю')
            self.selector.setCurrentIndex(-1)
        self.box.addWidget(self.selector)
        self.selector.currentIndexChanged.connect(self.select)
        self.add('new', 'Нова оселя', self.new)

    def select(self, *_args):
        selected = self.selector.get_selected_key()
        if selected is None:
            return
        try:
            self.workflows.select_household(selected)
        except HouseholdError as error:
            self.refresh()
            self.box.addWidget(label(str(error)))
            return
        self.on_success()

    def new(self):
        context = self.workflows.context
        if context is None:
            raise ValueError('Робочий простір недоступний')
        editor = self.editor('Нова оселя')
        editor.entry('name', 'Назва')
        editor.entry('address', 'Адреса')
        editor.action('Створити', lambda: self.workflows.create_household(context, editor.text('name'), editor.text('address')))
        return editor
