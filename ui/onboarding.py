"""GTK presentation for the framework-neutral initial configuration flow."""
from gi.repository import Gtk

from application.onboarding import CompleteInitialConfiguration, OnboardingError


class GtkInitialConfiguration:
    def __init__(self, workflow, on_complete, on_cancel):
        self._workflow = workflow
        self._on_complete = on_complete
        self._on_cancel = on_cancel
        self._selected = set()
        state = workflow.state()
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
