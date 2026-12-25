import os
import sys

from app_logging import setup_logging
from paths import APP_ID

LOGGER = setup_logging()

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('GdkPixbuf', '2.0')
gi.require_version('Adw', '1')
from gi.repository import GLib

from adapters.settings import SettingsStore
from application.backups import BackupError
from composition.gtk_application import UtilityTrackerApp
from composition.gtk_startup import run_gtk_with_backups
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from db_location import working_database_path


def _restart(argv):
    os.execv(sys.executable, [sys.executable, *argv])


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    GLib.set_application_name('UtilityTracker')
    try:
        sys.exit(run_gtk_with_backups(
            sys.argv, working_database_path, DatabaseWriterLock, UtilityTrackerApp,
            settings=SettingsStore(), restart=_restart,
        ))
    except (BackupError, DatabaseWriterLockError, OSError, ValueError) as error:
        LOGGER.error("%s", error)
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error
