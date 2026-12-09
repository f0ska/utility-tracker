"""GTK controls for the shared metering capability."""
# pyright: reportMissingImports=false
from collections.abc import Callable
from typing import cast

from gi.repository import Gtk

from application.desktop_contract import (
    ConflictError,
    DesktopWorkflowError,
    MutationResult,
    RefreshTarget,
)
from application.desktop_interfaces import DesktopMeteringWorkflows
from application.desktop_metering_contract import (
    MeteringBindingForm,
    MeteringScreen,
    MeterPreparation,
    SubmitMeteringPreparation,
)
from ui.dialogs import ModalWindow
from ui.form_style import (
    FormPage,
    action,
    actions,
    choice_row,
    entry_row,
    feedback,
    show_error,
)


def label(text):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_wrap(True)
    return widget


def button(box, text, callback, style='btn-secondary'):
    return action(box, text, callback, style)


class KeyDropDown(Gtk.DropDown):
    """Native caption selection with stable, opaque application keys."""

    def __init__(self):
        super().__init__()
        self._keys = []
        self._model = Gtk.StringList.new([])
        self.set_model(self._model)

    def get_selected_key(self):
        position = self.get_selected()
        return self._keys[position] if 0 <= position < len(self._keys) else None

    def set_selected_key(self, key):
        try:
            position = self._keys.index(key)
        except ValueError:
            return False
        self.set_selected(position)
        return True

    def replace_choices(self, items, selected=None):
        previous = self.get_selected_key() if selected is None else selected
        items = list(items)
        self._keys = [key for key, _caption in items]
        self._model.splice(0, self._model.get_n_items(), [caption for _key, caption in items])
        if not self.set_selected_key(previous):
            self.set_selected(0 if items else Gtk.INVALID_LIST_POSITION)


class GtkMeteringEditor:
    def __init__(self, workflows: DesktopMeteringWorkflows, form: MeterPreparation | MeteringBindingForm,
                 on_success: Callable[[MutationResult], None], parent=None):
        self.workflows = workflows
        self.form = form
        self.on_success = on_success
        self.window = ModalWindow(title='Лічильники', transient_for=parent)
        getattr(self.window, 'set_default_size')(600, 500)
        self.page = FormPage('Лічильники', modal=True)
        self.window.set_child(self.page.widget)
        self.widget = self.page.add_section()
        self.error = feedback()
        self.widget.append(self.error)
        self.entries = {}
        self.sources = {}
        self.source_values = {}
        self.confirm = Gtk.CheckButton(label='Підтверджую початкові показники зі збереженого місяця')
        if isinstance(form, MeterPreparation):
            self.widget.append(label(f'Місяць дії: {form.operation_month}'))
            if form.warning:
                self.widget.append(label(form.warning))
            if form.baseline_source_month:
                self.widget.append(label(f'Джерело початкових показників: {form.baseline_source_month}'))
            candidates = {c.channel_id: str(c.value) for c in form.baseline_candidates}
            for field in form.fields:
                entry = entry_row(self.widget, f'{field.role} ({field.unit})', candidates.get(field.channel_id, ''))
                self.entries[field.channel_id] = entry
            if form.baseline_candidates:
                self.widget.append(self.confirm)
        else:
            self.widget.append(label(form.title))
            self.widget.append(label('Ролі оплати та подання незалежні. Наявні реквізити оплати й звітів залишаються у «Рахунки».'))
            old = {c.component_id: (c.stream_id, c.channel_id) for c in form.expected.components} if form.expected else {}
            for component in form.components:
                combo = KeyDropDown()
                values = {str(i): (s.stream_id, s.channel_id) for i, s in enumerate(form.sources) if s.unit == component.measurement_unit}
                captions = {str(i): s.label for i, s in enumerate(form.sources)}
                selected = next((key for key, value in values.items() if value == old.get(component.component_id)), '')
                combo.replace_choices(([('', 'Оберіть джерело')] + [(key, captions[key]) for key in values]) if values else [], selected)
                combo.set_sensitive(not form.sources_pinned)
                choice_row(self.widget, component.title, combo, 'Немає сумісних джерел')
                self.sources[component.component_id] = combo
                self.source_values[component.component_id] = values
            self.payment = KeyDropDown()
            self.submission = KeyDropDown()
            for combo, title, value in ((self.payment, 'Рахунок для оплати', form.expected.payment_supplier_account_id if form.expected else None),
                                         (self.submission, 'Рахунок для подання', form.expected.submission_supplier_account_id if form.expected else None)):
                combo.replace_choices([('', 'Не задано')] + [(a.key, a.label) for a in form.accounts], value or '')
                choice_row(self.widget, title, combo, 'Немає сумісних джерел')
        save_style = 'btn-danger' if isinstance(form, MeterPreparation) and form.action == 'remove' else 'btn-primary'
        footer = self.page.add_actions()
        button(footer, 'Закрити / відкрити заново', self.window.destroy)
        self.save = button(footer, 'Зберегти', self._submit, save_style)

    def _submit(self):
        try:
            if isinstance(self.form, MeterPreparation):
                result = self.workflows.submit_metering_preparation(SubmitMeteringPreparation(
                    self.form, {key: entry.get_text() for key, entry in self.entries.items()}, self.confirm.get_active()))
            else:
                selections = {key: self.source_values[key].get(combo.get_selected_key()) for key, combo in self.sources.items()}
                if any(source is None for source in selections.values()):
                    show_error(self.error, 'Оберіть джерело для кожної складової')
                    return
                result = self.workflows.submit_metering_binding(self.form.submission(selections, self.payment.get_selected_key() or None, self.submission.get_selected_key() or None))
        except DesktopWorkflowError as error:
            show_error(self.error, str(error))
            if isinstance(error, ConflictError):
                self.save.set_sensitive(False)
            return
        self.on_success(result)
        self.window.destroy()


class GtkMetering:
    def __init__(self, workflows: DesktopMeteringWorkflows, on_success: Callable[[MutationResult], None],
                 *, allow_presets=True, open_final_period: Callable[[str], None] | None = None):
        self.workflows = workflows
        self.on_success = on_success
        self.allow_presets = allow_presets
        self.open_final_period = open_final_period
        creation_context = getattr(workflows, 'context', None)
        self.household_id = None
        self.dialogs = []
        self.page = FormPage('Лічильники')
        self.widget = self.page.widget
        self.layout = self.page.body
        self.error = feedback()
        self.page.header.append(self.error)
        self.content = self.page.add_section('Оселя')
        self.households = KeyDropDown()
        choice_row(self.content, 'Оселя', self.households, 'Немає осель')
        self._refreshing = False
        self.households.connect('notify::selected', self._select_household)
        self.name = self._entry('Назва нової оселі')
        self.address = self._entry('Адреса (необов’язково)')
        self.create_household = self._mutation('Створити оселю', lambda: self.workflows.create_metering_household(self.name.get_text(), self.address.get_text(), context=creation_context))
        self.content = self.page.add_section('Постачальник та особовий рахунок')
        self.supplier_name = self._entry('Назва постачальника')
        self.create_supplier = self._mutation('Створити постачальника', lambda: self.workflows.create_metering_supplier(self.supplier_name.get_text(), context=creation_context))
        self.suppliers = KeyDropDown()
        choice_row(self.content, 'Постачальник', self.suppliers, 'Спочатку додайте постачальника')
        self.account_number = self._entry('Особовий рахунок')
        self.create_account = self._mutation('Створити особовий рахунок', lambda: self.workflows.create_metering_account(self.household_id or '', self.suppliers.get_selected_key() or '', self.account_number.get_text(), context=creation_context))
        self.accounts = label('')
        self.content.append(self.accounts)
        self.content = self.page.add_section('Послуга та потік')
        self.services = KeyDropDown()
        choice_row(self.content, 'Шаблон послуги / налаштування зв’язків', self.services, 'Немає шаблонів послуг')
        service_actions = actions()
        self.content.append(service_actions)
        self.create_stream = button(service_actions, 'Створити потік', lambda: self._mutate(lambda: self.workflows.create_metering_stream(self.household_id or '', self.services.get_selected_key() or '', context=creation_context)), 'btn-primary')
        self.bind = button(service_actions, 'Налаштувати джерела та ролі рахунків', self._binding)
        self.streams = KeyDropDown()
        self.streams.connect('notify::selected', lambda _combo, _pspec: self._show_stream() if not self._refreshing else None)
        choice_row(self.content, 'Потік', self.streams, 'Спочатку створіть потік')
        self.content = self.page.add_section('Стан та історія лічильника')
        self.state = label('')
        self.content.append(self.state)
        self.history = label('')
        self.history.set_selectable(True)
        self.content.append(self.history)
        state_actions = actions()
        self.content.append(state_actions)
        self.adopt_present = button(state_actions, 'Почати облік: лічильник є', lambda: self._prepare('adoption', True))
        self.adopt_absent = button(state_actions, 'Почати облік: лічильника немає', lambda: self._prepare('adoption', False))
        self.install = button(state_actions, 'Встановити', lambda: self._prepare('install', None))
        self.remove = button(state_actions, 'Зняти', lambda: self._prepare('remove', None), 'btn-danger')

    def _entry(self, text):
        return entry_row(self.content, text)

    def _mutation(self, text, mutation):
        area = actions()
        self.content.append(area)
        return button(area, text, lambda: self._mutate(mutation), 'btn-primary')

    def _mutate(self, mutation):
        try:
            result = mutation()
        except DesktopWorkflowError as error:
            show_error(self.error, str(error))
            return
        self.error.set_text('')
        self.refresh()
        self.on_success(result)

    def _select_household(self, _combo, _pspec):
        selected = self.households.get_selected_key()
        if self._refreshing or selected == self.household_id:
            return
        self.household_id = selected
        self.refresh()

    def refresh(self):
        from application.desktop_interfaces import DesktopWorkflows
        from ui.households import GtkHouseholdMeters, household_mode
        if household_mode(self.workflows):
            if not hasattr(self, 'household'):
                self.household = GtkHouseholdMeters(
                    cast(DesktopWorkflows, self.workflows),
                    lambda: self.on_success(MutationResult('Збережено', frozenset(RefreshTarget))),
                    allow_presets=self.allow_presets, open_final_period=self.open_final_period,
                )
            self.household.widget.set_child(None)
            self.widget.set_child(self.household.box)
            self.household.refresh()
            return
        self.widget.set_child(self.page.clamp)
        screen = self.workflows.metering_screen(self.household_id)
        assert isinstance(screen, MeteringScreen)
        self.screen = screen
        self.household_id = screen.household_id
        self._refreshing = True
        try:
            self.households.replace_choices([(h.key, h.label) for h in screen.households], screen.household_id)
            self.suppliers.replace_choices([(s.key, s.label) for s in screen.suppliers])
            self.services.replace_choices([(s.key, s.label) for s in screen.services])
            self.streams.replace_choices([(s.snapshot.stream.stream_id, s.label) for s in screen.streams])
        finally:
            self._refreshing = False
        self.accounts.set_text('Особові рахунки: ' + '; '.join(a.label for a in screen.accounts))
        self._show_stream()

    def _show_stream(self):
        view = next((s for s in self.screen.streams if s.snapshot.stream.stream_id == self.streams.get_selected_key()), None)
        for control in (self.adopt_present, self.adopt_absent, self.install, self.remove):
            control.set_visible(False)
        if view is None:
            self.state.set_text('Створіть потік і налаштуйте зв’язки послуги')
            self.history.set_text('')
            return
        opened = any(e.closing is None for e in view.snapshot.episodes)
        self.state.set_text(('Активний лічильник' if opened else 'Лічильника немає') if view.activated else 'Облік ще не розпочато')
        lines = []
        for number, episode in enumerate(sorted(view.snapshot.episodes, key=lambda e: e.opening), 1):
            def values(items):
                return ', '.join(f'{v.channel_id}: {v.value}' for v in items)
            lines.append(f'Епізод {number}: {episode.opening.month} ({values(episode.opening_values)}) → ' +
                         (f'знято {episode.closing.month} ({values(episode.closing_values or ())})' if episode.closing else 'відкритий'))
        self.history.set_text('\n'.join(lines))
        if view.activated:
            (self.remove if opened else self.install).set_visible(True)
        elif not view.snapshot.episodes:
            self.adopt_present.set_visible(True)
            self.adopt_absent.set_visible(True)
        else:
            self.state.set_text('Історія існує; початкова активація такої історії не підтримується')

    def _open(self, loader):
        try:
            form = loader()
        except DesktopWorkflowError as error:
            show_error(self.error, str(error))
            return
        self.error.set_text('')
        root = self.widget.get_root()
        dialog = GtkMeteringEditor(self.workflows, form, self._success, root if isinstance(root, Gtk.Window) else None)
        self.dialogs.append(dialog)
        dialog.window.present()

    def _success(self, result):
        self.refresh()
        self.on_success(result)

    def _binding(self):
        self._open(lambda: self.workflows.metering_binding_form(self.household_id or '', self.services.get_selected_key() or ''))

    def _prepare(self, action, presence):
        self._open(lambda: self.workflows.prepare_adoption(self.household_id or '', self.streams.get_selected_key() or '', presence)
                   if action == 'adoption' else self.workflows.prepare_operation(self.household_id or '', self.streams.get_selected_key() or '', action))
