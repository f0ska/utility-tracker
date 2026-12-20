"""Database startup and argument coordination for the GTK launcher."""
import argparse
import os
from pathlib import Path

import db
from adapters.onboarding_sqlite import (
    OnboardingPersistenceError,
    SQLiteCatalogueInitialConfiguration,
)
from application.desktop.household_workflow import kyiv_clock
from application.onboarding import OnboardingError


def prepare_gtk_arguments(argv, default_database):
    """Select an explicit existing SQLite database and preserve GTK arguments."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--database")
    options, remaining = parser.parse_known_args(argv[1:])
    if options.database is None:
        return default_database(), False, [argv[0], *remaining]
    path = Path(options.database).expanduser().resolve()
    try:
        if not path.is_file():
            raise ValueError("not a regular file")
        with path.open("rb") as database:
            if database.read(16) != b"SQLite format 3\x00":
                raise ValueError("not a SQLite database")
    except (OSError, ValueError) as error:
        raise ValueError(f"Invalid --database path {path}: {error}") from error
    return path, True, [argv[0], *remaining]


def run_gtk_application(argv, default_database, lock_factory, app_factory):
    database, standalone, gtk_argv = prepare_gtk_arguments(argv, default_database)
    with lock_factory(database) as writer_lock:
        app = app_factory(database=database, writer_lock=writer_lock, standalone=standalone)
        return app.run(gtk_argv)


class GtkStartupCoordinator:
    """Publishes a catalogue database before composing GTK for a fresh target."""
    def __init__(
        self, database, build_application, before_build=None, clock=kyiv_clock,
    ):
        self._database = database
        self._build_application = build_application
        self._before_build = before_build
        self._clock = clock
        self.needs_catalogue = database is not None and not os.path.lexists(database)
        self._published = False

    def desktop(self):
        if self.needs_catalogue:
            return None
        return self._build_application(database=self._database, clock=self._clock)

    @staticmethod
    def catalogue_origin(database):
        return database is not None and db.database_origin(database) == db.CATALOGUE_DATABASE_ORIGIN

    def initialize_catalogue(self):
        """Provision the default GTK shell before any household has been created."""
        if not self.needs_catalogue:
            raise OnboardingError("Початкове налаштування вже завершено")
        if not self._published:
            try:
                SQLiteCatalogueInitialConfiguration(self._database, now=self._clock()).complete()
            except OnboardingPersistenceError as error:
                raise OnboardingError(str(error)) from error
            self._published = True
        if self._before_build is not None:
            self._before_build()
        desktop = self._build_application(database=self._database, clock=self._clock)
        self.needs_catalogue = False
        return desktop
