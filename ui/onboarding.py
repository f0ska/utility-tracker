"""GTK presentation for the framework-neutral initial configuration flow."""
from gi.repository import Gtk, Pango

from application.onboarding import (
    CompleteHouseholdConfiguration,
    CompleteInitialConfiguration,
    HouseholdInitialService,
    OnboardingError,
)
from ui.form_style import FormPage, actions, entry_row, feedback, section, show_error


def _wrap_check_caption(check):
    child = check.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label):
            child.set_wrap(True)
            child.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            child.set_width_chars(1)
            child.set_ellipsize(Pango.EllipsizeMode.NONE)
        child = child.get_next_sibling()


class GtkInitialConfiguration:
    def __init__(self, workflow, on_complete, on_cancel):
        self._workflow = workflow
        self._on_complete = on_complete
        self._on_cancel = on_cancel
        self._selected = set()
        state = workflow.state()
        if getattr(state, "household_setup", False):
            self._build_household(state)
            return
        self.page = FormPage('Початкове налаштування', 'Оберіть послуги')
        self.widget = self.page.widget
        self._legacy_box = self.page.body
        self.error = feedback()
        self.page.header.append(self.error)
        self._accounts = {}
        self._preset_accounts = {}
        self._checks = {}
        for preset in state.presets:
            check = Gtk.CheckButton(label=preset.title)
            _wrap_check_caption(check)
            check.connect("toggled", self._toggled, preset.key)
            self._checks[preset.key] = check
            group = self.page.add_section(preset.title)
            group.add(check)
            entry = entry_row(group, f"Особовий рахунок: {preset.title}")
            self._accounts[preset.account_key] = entry
            self._preset_accounts[preset.key] = preset.account_key
        self.page.header.append(Gtk.Label(label=state.helper, xalign=0, wrap=True))
        actions = self.page.add_actions()
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class('btn-secondary')
        cancel.add_css_class("form-native-action")
        cancel.connect("clicked", lambda *_: on_cancel())
        complete = Gtk.Button(label="Продовжити")
        complete.add_css_class('btn-primary')
        complete.add_css_class("form-native-action")
        complete.add_css_class('suggested-action')
        complete.connect("clicked", self._complete)
        cancel.set_halign(Gtk.Align.END)
        actions.append(cancel)
        complete.set_halign(Gtk.Align.END)
        actions.append(complete)

    def _toggled(self, check, key):
        if check.get_active():
            self._selected.add(key)
        else:
            self._selected.discard(key)
        if key == "gas" and check.get_active():
            self._checks["gas_dist"].set_active(True)

    def _complete(self, *_):
        accounts = {
            self._preset_accounts[key]: self._accounts[self._preset_accounts[key]].get_text()
            for key in self._selected
        }
        try:
            self._workflow.complete(CompleteInitialConfiguration(tuple(self._selected), accounts))
        except (OnboardingError, RuntimeError) as error:
            show_error(self.error, str(error))
            return
        self.error.set_text('')
        self._on_complete()

    def _build_household(self, state):
        from datetime import datetime, timedelta

        self.page = FormPage('Нова оселя', 'Старі записи не переносяться')
        self.widget = self.page.widget
        self._household_box = self.page.body
        self.error = feedback()
        self.page.header.append(self.error)
        details = self.page.add_section('Оселя')
        self.name = entry_row(details, 'Назва оселі')
        self.address = entry_row(details, 'Адреса (необов’язково)')
        self.month = entry_row(details, 'Перший місяць (РРРР-ММ)',
                               (datetime.now().replace(day=1) - timedelta(days=1)).strftime('%Y-%m'))
        self.rows = []
        self.add_buttons = {}
        presets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        presets.set_margin_top(24)
        self.page.body.append(presets)
        presets.append(Gtk.Label(label=state.helper, wrap=True, xalign=0))
        preset_actions = actions()
        presets.append(preset_actions)
        for preset in state.presets:
            button = Gtk.Button(label=f'Додати: {preset.title}')
            button.add_css_class('btn-secondary')
            button.add_css_class("form-native-action")
            button.set_halign(Gtk.Align.END)
            button.connect('clicked', lambda _b, p=preset: self._add_household_service(p))
            self.add_buttons[preset.key] = button
            preset_actions.append(button)
        self.cancel = Gtk.Button(label='Скасувати')
        self.cancel.add_css_class('btn-secondary')
        self.cancel.add_css_class("form-native-action")
        self.cancel.set_halign(Gtk.Align.END)
        self.cancel.connect('clicked', lambda *_: self._on_cancel())
        self.complete = Gtk.Button(label='Створити оселю')
        self.complete.add_css_class('btn-primary')
        self.complete.add_css_class("form-native-action")
        self.complete.add_css_class('suggested-action')
        self.complete.set_halign(Gtk.Align.END)
        self.complete.connect('clicked', self._complete_household)
        self.actions = self.page.add_actions()
        self.cancel.set_halign(Gtk.Align.END)
        self.actions.append(self.cancel)
        self.complete.set_halign(Gtk.Align.END)
        self.actions.append(self.complete)

    def _add_household_service(self, preset):
        box = section(preset.title, card=True)
        box.set_margin_top(24)
        title = entry_row(box, 'Назва послуги', preset.title)
        account = entry_row(box, 'Особовий рахунок (необов’язково)')
        rates, openings = {}, {}
        for component in preset.components:
            entry = entry_row(box, f'Ставка: {component.title}')
            rates[component.key] = entry
        present = Gtk.CheckButton(label='Лічильник встановлено: ввести початкові показники вручну')
        _wrap_check_caption(present)
        if preset.channels:
            box.append(present)
        for channel in preset.channels:
            entry = entry_row(box, f'Початковий показник: {channel.title}')
            openings[channel.key] = entry
            entry.get_parent().set_visible(present.get_active())
            present.connect('toggled', lambda check, field=entry.get_parent(): field.set_visible(check.get_active()))
        row = (preset.key, title, account, rates, openings, present, box)
        self.rows.append(row)
        remove = Gtk.Button(label='Прибрати цю послугу')
        remove.add_css_class('btn-danger')
        remove.add_css_class("form-native-action")
        remove.add_css_class('destructive-action')
        remove.set_halign(Gtk.Align.END)
        remove.connect('clicked', lambda *_: (self.rows.remove(row), self._household_box.remove(box)))
        remove_actions = actions()
        box.append(remove_actions)
        remove_actions.append(remove)
        footer = self.actions
        self._household_box.insert_child_after(box, footer.get_prev_sibling())

    def _complete_household(self, *_):
        command = CompleteHouseholdConfiguration(self.name.get_text(), self.address.get_text(), self.month.get_text(), tuple(
            HouseholdInitialService(key, title.get_text(), account.get_text(), tuple((k, e.get_text()) for k, e in rates.items()), tuple((k, e.get_text()) for k, e in openings.items()) if present.get_active() else None)
            for key, title, account, rates, openings, present, _box in self.rows
        ))
        try:
            self._workflow.complete(command)
        except (ValueError, RuntimeError) as error:
            show_error(self.error, str(error))
            return
        self.error.set_text('')
        self._on_complete()
