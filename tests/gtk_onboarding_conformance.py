# pyright: reportMissingImports=false
import unittest

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from application.onboarding import OnboardingError, OnboardingState  # noqa: E402
from core.service_presets import BUILT_IN_PRESETS  # noqa: E402
from ui.onboarding import GtkInitialConfiguration  # noqa: E402


def removal_button(widget):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Button) and child.get_label() == 'Прибрати цю послугу':
            return child
        found = removal_button(child)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


class RecordingWorkflow:
    def __init__(self):
        self.commands = []

    def state(self):
        return OnboardingState(BUILT_IN_PRESETS.all())

    def complete(self, command):
        self.commands.append(command)
        if not command.selected_keys:
            raise OnboardingError("Оберіть хоча б одну послугу")


class GtkInitialConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()

    def build(self):
        self.workflow = RecordingWorkflow()
        self.completed = 0
        self.cancelled = 0
        return GtkInitialConfiguration(
            self.workflow,
            lambda: setattr(self, "completed", self.completed + 1),
            lambda: setattr(self, "cancelled", self.cancelled + 1),
        )

    def test_render_order_dependency_and_explicit_uncheck(self):
        widget = self.build()
        self.assertEqual(
            [preset.title for preset in BUILT_IN_PRESETS.all()],
            [check.get_label() for check in widget._checks.values()],
        )
        widget._checks["gas"].set_active(True)
        self.assertTrue(widget._checks["gas_dist"].get_active())
        widget._checks["gas_dist"].set_active(False)
        widget._complete()
        self.assertEqual(("gas",), self.workflow.commands[-1].selected_keys)

    def test_account_zero_error_and_cancel(self):
        widget = self.build()
        widget._complete()
        self.assertEqual("Оберіть хоча б одну послугу", widget.error.get_text())
        self.assertEqual(0, self.completed)
        widget._checks["water"].set_active(True)
        widget._accounts["water"].set_text(" 42 ")
        widget._complete()
        self.assertEqual({"water": " 42 "}, self.workflow.commands[-1].accounts)
        self.assertEqual(1, self.completed)
        widget._on_cancel()
        self.assertEqual(1, self.cancelled)

    def test_realized_household_all_presets_duplicates_and_repeated_validation(self):
        import os
        import subprocess
        import time
        from datetime import datetime
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from gi.repository import Gdk, GdkX11, GLib, Graphene

        from adapters.onboarding_sqlite import SQLiteHouseholdInitialConfiguration
        from application.onboarding import HouseholdOnboardingWorkflow
        from ui.styles import install_application_styles
        install_application_styles(Gdk.Display.get_default())
        def frames():
            for _ in range(12):
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(.005)
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'fixture.sqlite'
            workflow = HouseholdOnboardingWorkflow(SQLiteHouseholdInitialConfiguration(target, now=datetime(2026, 2, 21)))
            page = GtkInitialConfiguration(workflow, lambda: self.fail('invalid form completed'), lambda: None)
            window = Gtk.Window(title='Fixture household onboarding')
            self.addCleanup(window.destroy)
            window.set_child(page.widget)
            for preset in BUILT_IN_PRESETS.all():
                page.add_buttons[preset.key].emit('clicked')
            page.add_buttons['water'].emit('clicked')
            self.assertEqual(len(BUILT_IN_PRESETS.all()) + 1, len(page.rows))
            page.address.set_text('Retained fixture address')
            for size in ((1024, 700), (1200, 800)):
                window.set_default_size(*size)
                window.present()
                frames()
                self.assertEqual(size, (window.get_width(), window.get_height()))
                for row in page.rows:
                    self.assertTrue(row[-1].has_css_class('main-content-card'))
                    self.assertLess(row[-1].get_width(), window.get_width())
                    remove = removal_button(row[-1])
                    self.assertIsNotNone(remove)
                    assert remove is not None
                    self.assertTrue(remove.has_css_class('btn-danger'))
                    for entry in row[4].values():
                        self.assertFalse(entry.get_parent().get_visible())
                    row[5].set_active(True)
                    for entry in row[4].values():
                        self.assertTrue(entry.get_parent().get_visible())
                    row[5].set_active(False)
                adjustment = page.widget.get_vadjustment()
                self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
                for _ in range(2):
                    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
                    page.complete.emit('clicked')
                    frames()
                    self.assertTrue(page.error.get_visible())
                    self.assertTrue(page.error.get_wrap())
                    self.assertIs(window.get_focus(), page.error)
                    self.assertTrue(page.error.has_css_class('form-error'))
                    ok, point = page.error.compute_point(page.widget, Graphene.Point())
                    self.assertTrue(ok)
                    self.assertGreaterEqual(point.y, 0)
                    self.assertLessEqual(point.y + page.error.get_height(), page.widget.get_height())
                    self.assertEqual('Retained fixture address', page.address.get_text())
                capture = os.environ.get('KOMUNALKA_GTK_CAPTURE_DIR')
                if capture:
                    xid = GdkX11.X11Surface.get_xid(window.get_surface())
                    subprocess.run(['import', '-window', str(xid), str(Path(capture) / f'onboarding-expanded-{size[0]}.png')], check=True)
                    for row in (page.rows[0], page.rows[2]):
                        ok, point = row[-1].compute_point(page.widget.get_child(), Graphene.Point())
                        self.assertTrue(ok)
                        adjustment.set_value(max(0, point.y - 24))
                        frames()
                        subprocess.run(['import', '-window', str(xid), str(Path(capture) / f'onboarding-row-{row[0]}-{size[0]}.png')], check=True)
            self.assertFalse(target.exists())
            count = len(page.rows)
            remove = removal_button(page.rows[-1][-1])
            assert remove is not None
            remove.emit('clicked')
            self.assertEqual(count - 1, len(page.rows))

    def test_legacy_repeated_validation_visible_and_input_retained(self):
        import time

        from gi.repository import GLib
        page = self.build()
        page._accounts['water'].set_text('Unchanged')
        window = Gtk.Window()
        self.addCleanup(window.destroy)
        window.set_default_size(1024, 700)
        window.set_child(page.widget)
        window.present()
        for _ in range(2):
            page._complete()
            for _ in range(15):
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(.005)
            self.assertIs(window.get_focus(), page.error)
            self.assertTrue(page.error.get_visible())
            self.assertTrue(page.error.get_wrap())
            self.assertTrue(page.error.has_css_class('form-error'))
            self.assertEqual('Unchanged', page._accounts['water'].get_text())
        page.error.set_text('')
        self.assertFalse(page.error.get_visible())
