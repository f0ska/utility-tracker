"""GTK presentation for the framework-neutral initial configuration flow."""
from gi.repository import Gtk

from application.onboarding import (
    CompleteHouseholdConfiguration,
    CompleteInitialConfiguration,
    HouseholdInitialService,
    OnboardingError,
)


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
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.widget.set_margin_top(32)
        self.widget.set_margin_bottom(32)
        self.widget.set_margin_start(32)
        self.widget.set_margin_end(32)
        self.widget.append(Gtk.Label(label="Початкове налаштування", xalign=0))
        self.widget.append(Gtk.Label(label="Оберіть послуги", xalign=0))
        self._accounts = {}
        self._preset_accounts = {}
        self._checks = {}
        for preset in state.presets:
            check = Gtk.CheckButton(label=preset.title)
            check.connect("toggled", self._toggled, preset.key)
            self._checks[preset.key] = check
            self.widget.append(check)
            entry = Gtk.Entry(placeholder_text=f"Особовий рахунок: {preset.title}")
            self._accounts[preset.account_key] = entry
            self._preset_accounts[preset.key] = preset.account_key
            self.widget.append(entry)
        self.error = Gtk.Label(xalign=0)
        self.error.add_css_class("error")
        self.widget.append(self.error)
        self.widget.append(Gtk.Label(label=state.helper, xalign=0))
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cancel = Gtk.Button(label="Скасувати")
        cancel.connect("clicked", lambda *_: on_cancel())
        complete = Gtk.Button(label="Продовжити")
        complete.connect("clicked", self._complete)
        actions.append(cancel)
        actions.append(complete)
        self.widget.append(actions)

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
            self.error.set_text(str(error))
            return
        self._on_complete()

    def _build_household(self, state):
        from datetime import datetime, timedelta

        self._household_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.widget = Gtk.ScrolledWindow()
        self.widget.set_vexpand(True)
        self.widget.set_child(self._household_box)
        self.name = Gtk.Entry(placeholder_text='Назва оселі')
        self.address = Gtk.Entry(placeholder_text='Адреса (необов’язково)')
        self.month = Gtk.Entry(placeholder_text='Перший місяць YYYY-MM')
        self.month.set_text((datetime.now().replace(day=1) - timedelta(days=1)).strftime('%Y-%m'))
        for widget in (Gtk.Label(label='Нова оселя: старі записи не переносяться', xalign=0), self.name, self.address, self.month):
            self._household_box.append(widget)
        self.rows = []
        self.add_buttons = {}
        for preset in state.presets:
            button = Gtk.Button(label=f'Додати: {preset.title}')
            button.connect('clicked', lambda _b, p=preset: self._add_household_service(p))
            self.add_buttons[preset.key] = button
            self._household_box.append(button)
        self.error = Gtk.Label(xalign=0)
        self._household_box.append(self.error)
        self._household_box.append(Gtk.Label(label=state.helper, wrap=True, xalign=0))
        self.cancel = Gtk.Button(label='Скасувати')
        self.cancel.connect('clicked', lambda *_: self._on_cancel())
        self.complete = Gtk.Button(label='Створити оселю')
        self.complete.connect('clicked', self._complete_household)
        self._household_box.append(self.cancel)
        self._household_box.append(self.complete)

    def _add_household_service(self, preset):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = Gtk.Entry(placeholder_text='Назва послуги')
        title.set_text(preset.title)
        account = Gtk.Entry(placeholder_text='Особовий рахунок (необов’язково)')
        box.append(title)
        box.append(account)
        rates, openings = {}, {}
        for component in preset.components:
            entry = Gtk.Entry(placeholder_text=f'Ставка: {component.title}')
            rates[component.key] = entry
            box.append(entry)
        present = Gtk.CheckButton(label='Лічильник встановлено: ввести початкові показники вручну')
        if preset.channels:
            box.append(present)
        for channel in preset.channels:
            entry = Gtk.Entry(placeholder_text=f'Початковий показник: {channel.title}')
            openings[channel.key] = entry
            box.append(entry)
        row = (preset.key, title, account, rates, openings, present, box)
        self.rows.append(row)
        remove = Gtk.Button(label='Прибрати цю послугу')
        remove.connect('clicked', lambda *_: (self.rows.remove(row), self._household_box.remove(box)))
        box.append(remove)
        self._household_box.append(box)

    def _complete_household(self, *_):
        command = CompleteHouseholdConfiguration(self.name.get_text(), self.address.get_text(), self.month.get_text(), tuple(
            HouseholdInitialService(key, title.get_text(), account.get_text(), tuple((k, e.get_text()) for k, e in rates.items()), tuple((k, e.get_text()) for k, e in openings.items()) if present.get_active() else None)
            for key, title, account, rates, openings, present, _box in self.rows
        ))
        try:
            self._workflow.complete(command)
        except (ValueError, RuntimeError) as error:
            self.error.set_text(str(error))
            return
        self.error.set_text('')
        self._on_complete()
