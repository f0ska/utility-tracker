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

from composition.gtk_application import UtilityTrackerApp
from composition.gtk_startup import run_gtk_application
from database_safety import DatabaseWriterLock, DatabaseWriterLockError
from paths import database_path

if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    GLib.set_application_name('UtilityTracker')
    try:
        sys.exit(run_gtk_application(
            sys.argv, database_path, DatabaseWriterLock, UtilityTrackerApp,
        ))
    except (DatabaseWriterLockError, ValueError) as error:
        LOGGER.error("%s", error)
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error
