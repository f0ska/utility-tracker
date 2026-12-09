"""Native GTK startup against a recovered legacy database."""
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gio, Gtk  # noqa: E402

from adapters.household_migration import apply, preview  # noqa: E402
from adapters.legacy_recovery import recover_legacy_database  # noqa: E402
from app_gtk import UtilityTrackerApp  # noqa: E402
from tests.test_household_migration import MigrationFixture  # noqa: E402


class GtkLegacyRecoveryConformance(MigrationFixture):
    def test_recovered_database_is_standalone_and_remains_writable(self):
        Gtk.init()
        self.conn.execute("UPDATE metering_activations SET first_month='2027-01'")
        self.conn.commit()
        self.raw = self.mapping()
        manifest = self.manifest()
        apply(self.conn, manifest, preview(self.conn, manifest))
        destination = Path(self.path).with_name('gtk-restored.sqlite3')
        with patch('database_safety.user_state_dir', return_value=destination.parent / 'state'):
            recover_legacy_database(Path(self.path), destination)
        with patch.object(UtilityTrackerApp, 'install_system_icon'):
            app = UtilityTrackerApp(database=destination, standalone=True)
            self.assertTrue(app.get_flags() & Gio.ApplicationFlags.NON_UNIQUE)
            workflows = app.workflows
            assert workflows is not None
            context = workflows.context
            assert context is not None
            self.assertEqual('legacy', context.workspace_kind)
            form = workflows.period_form()
            values = {field.key: ('200' if '.reading.' in field.key else '1')
                      for group in form.groups for field in group.fields if field.editable}
            workflows.submit_period(form.submission(values))
            report = workflows.quick_report(form.period)
            self.assertTrue(report)
            reopened = UtilityTrackerApp(database=destination, standalone=True)
            reopened_workflows = reopened.workflows
            assert reopened_workflows is not None
            self.assertEqual(report, reopened_workflows.quick_report(form.period))
