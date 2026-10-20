"""GTK presentation for the framework-neutral initial configuration flow."""
from gi.repository import Gtk

from application.onboarding import (
    CompleteHouseholdConfiguration,
    CompleteInitialConfiguration,
    HouseholdInitialService,
    OnboardingError,
)
from ui.form_style import feedback, padded, section, show_error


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
        self.widget = Gtk.ScrolledWindow()
        self._legacy_box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 24)
        self.widget.set_child(self._legacy_box)
        self.widget.set_margin_top(32)
        self.widget.set_margin_bottom(32)
        self.widget.set_margin_start(32)
        self.widget.set_margin_end(32)
        self._legacy_box.append(Gtk.Label(label="Початкове налаштування", xalign=0))
        self._legacy_box.append(Gtk.Label(label="Оберіть послуги", xalign=0))
        self.error = feedback()
        self._legacy_box.append(self.error)
        self._accounts = {}
        self._preset_accounts = {}
        self._checks = {}
        for preset in state.presets:
            check = Gtk.CheckButton(label=preset.title)
            check.connect("toggled", self._toggled, preset.key)
            self._checks[preset.key] = check
            self._legacy_box.append(check)
            entry = Gtk.Entry(placeholder_text=f"Особовий рахунок: {preset.title}")
            self._accounts[preset.account_key] = entry
            self._preset_accounts[preset.key] = preset.account_key
            self._legacy_box.append(entry)
        self._legacy_box.append(Gtk.Label(label=state.helper, xalign=0, wrap=True))
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cancel = Gtk.Button(label="Скасувати")
        cancel.add_css_class('btn-secondary')
        cancel.connect("clicked", lambda *_: on_cancel())
        complete = Gtk.Button(label="Продовжити")
        complete.add_css_class('btn-primary')
        complete.connect("clicked", self._complete)
        actions.append(cancel)
        actions.append(complete)
        self._legacy_box.append(actions)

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

        self._household_box = padded(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), 24)
        self.error = feedback()
        self._household_box.append(self.error)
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
            button.add_css_class('btn-secondary')
            button.set_halign(Gtk.Align.START)
            button.connect('clicked', lambda _b, p=preset: self._add_household_service(p))
            self.add_buttons[preset.key] = button
            self._household_box.append(button)
        self._household_box.append(Gtk.Label(label=state.helper, wrap=True, xalign=0))
        self.cancel = Gtk.Button(label='Скасувати')
        self.cancel.add_css_class('btn-secondary')
        self.cancel.set_halign(Gtk.Align.START)
        self.cancel.connect('clicked', lambda *_: self._on_cancel())
        self.complete = Gtk.Button(label='Створити оселю')
        self.complete.add_css_class('btn-primary')
        self.complete.set_halign(Gtk.Align.START)
        self.complete.connect('clicked', self._complete_household)
        self._household_box.append(self.cancel)
        self._household_box.append(self.complete)

    def _add_household_service(self, preset):
        box = section(preset.title)
        box.add_css_class('sub-card')
        title = Gtk.Entry(placeholder_text='Назва послуги')
        title.set_text(preset.title)
        account = Gtk.Entry(placeholder_text='Особовий рахунок (необов’язково)')
        box.append(Gtk.Label(label='Назва послуги', xalign=0))
        box.append(title)
        box.append(Gtk.Label(label='Особовий рахунок (необов’язково)', xalign=0))
        box.append(account)
        rates, openings = {}, {}
        for component in preset.components:
            entry = Gtk.Entry(placeholder_text=f'Ставка: {component.title}')
            box.append(Gtk.Label(label=f'Ставка: {component.title}', xalign=0, wrap=True))
            rates[component.key] = entry
            box.append(entry)
        present = Gtk.CheckButton(label='Лічильник встановлено: ввести початкові показники вручну')
        if preset.channels:
            box.append(present)
        for channel in preset.channels:
            entry = Gtk.Entry(placeholder_text=f'Початковий показник: {channel.title}')
            box.append(Gtk.Label(label=f'Початковий показник: {channel.title}', xalign=0, wrap=True))
            openings[channel.key] = entry
            box.append(entry)
        row = (preset.key, title, account, rates, openings, present, box)
        self.rows.append(row)
        remove = Gtk.Button(label='Прибрати цю послугу')
        remove.add_css_class('btn-danger')
        remove.set_halign(Gtk.Align.START)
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
            show_error(self.error, str(error))
            return
        self.error.set_text('')
        self._on_complete()
