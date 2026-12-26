"""Recovered source storage opens in the neutral GTK shell without accounting effects."""
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gio, Gtk  # noqa: E402

import db  # noqa: E402
from adapters.household_migration import apply, preview  # noqa: E402
from adapters.legacy_recovery import recover_legacy_database  # noqa: E402
from composition.gtk_application import UtilityTrackerApp  # noqa: E402
from composition.launch import WorkspaceLaunch  # noqa: E402
from tests.test_household_migration import MigrationFixture  # noqa: E402


class GtkLegacyRecoveryConformance(MigrationFixture):
    def test_recovered_database_opens_standalone_without_a_workspace(self):
        Gtk.init()
        self.conn.execute("UPDATE metering_activations SET first_month='2027-01'")
        self.conn.commit()
        self.raw = self.mapping()
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('gtk-restored.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            recover_legacy_database(Path(self.path), destination)
        with db.get_connection(destination) as snapshot:
            source_tables = ('readings', 'tariffs', 'accounts', 'utility_services', 'charges')
            def facts():
                return {table: tuple(tuple(row) for row in snapshot.execute(f'SELECT * FROM {table}'))
                        for table in source_tables}
            before = facts()
            app = UtilityTrackerApp(WorkspaceLaunch(database=destination, standalone=True))
            self.assertTrue(app.get_flags() & Gio.ApplicationFlags.NON_UNIQUE)
            app.win = Gtk.Window()
            self.addCleanup(app.win.destroy)
            app.build_ui()
            selector = app.household_selector.view.selector
            assert selector is not None
            self.assertIsNone(selector.get_selected_key())
            self.assertFalse(app.btn_readings.get_sensitive())
            self.assertIn('Оберіть оселю', app.dashboard_warning.get_label())
            with patch.object(app.workflows, 'period_form') as period_form:
                app.show_readings_entry_dialog()
                period_form.assert_not_called()
            self.assertEqual(before, facts())
