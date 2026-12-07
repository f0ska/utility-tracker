"""Import-safe startup decision for the GTK adapter."""
import argparse
import os
from pathlib import Path

import db
from adapters.onboarding_sqlite import (
    OnboardingPersistenceError,
    SQLiteCatalogueInitialConfiguration,
    SQLiteHouseholdInitialConfiguration,
    SQLiteInitialConfiguration,
)
from application.composition import kyiv_clock
from application.onboarding import (
    CompleteHouseholdConfiguration,
    HouseholdOnboardingWorkflow,
    OnboardingError,
    OnboardingWorkflow,
)
from core.service_presets import BUILT_IN_PRESETS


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
    """Defers ordinary composition until an absent target is configured."""
    def __init__(
        self, database, build_application, provisioning_factory=SQLiteInitialConfiguration,
        before_build=None, clock=kyiv_clock, household_setup=False,
    ):
        self._database = database
        self._build_application = build_application
        self._provisioning_factory = provisioning_factory
        self._before_build = before_build
        self._clock = clock
        self._household_setup = household_setup
        self.needs_onboarding = database is not None and not os.path.lexists(database)
        self._onboarding = None
        self.completed_desktop = None

    def _onboarding_workflow(self):
        if self._onboarding is None:
            factory = SQLiteHouseholdInitialConfiguration if self._household_setup else self._provisioning_factory
            workflow = HouseholdOnboardingWorkflow if self._household_setup else OnboardingWorkflow
            self._onboarding = workflow(factory(
                self._database, now=self._clock(),
            ))
        return self._onboarding

    def desktop(self):
        if self.needs_onboarding:
            return None
        return self._build_application(database=self._database, clock=self._clock)

    @staticmethod
    def catalogue_origin(database):
        return database is not None and db.database_origin(database) == db.CATALOGUE_DATABASE_ORIGIN

    def initialize_catalogue(self):
        """Provision the default GTK shell before any household has been created."""
        if not self.needs_onboarding:
            raise OnboardingError("Початкове налаштування вже завершено")
        try:
            SQLiteCatalogueInitialConfiguration(self._database, now=self._clock()).complete()
        except OnboardingPersistenceError as error:
            raise OnboardingError(str(error)) from error
        return self._activate_published_database()

    def onboarding(self):
        if not self.needs_onboarding:
            raise RuntimeError("Initial configuration is not required")
        if self._onboarding is None:
            self._onboarding_workflow()
        return self

    def state(self):
        return self._onboarding_workflow().state()

    def complete(self, command):
        self._onboarding_workflow().complete(command)
        return self._activate_published_database()

    def complete_first_household(self, name: str, address: str):
        """Publish the GTK starter database with just its first household."""
        if not self.needs_onboarding or not self._household_setup:
            raise OnboardingError("Початкове налаштування вже завершено")
        if not name.strip():
            raise OnboardingError("Вкажіть назву оселі")
        now = self._clock()
        command = CompleteHouseholdConfiguration(name, address, now.strftime("%Y-%m"), ())
        try:
            SQLiteHouseholdInitialConfiguration(self._database, now=now).complete(command, {}, BUILT_IN_PRESETS)
        except OnboardingPersistenceError as error:
            raise OnboardingError(str(error)) from error
        return self._activate_published_database()

    def _activate_published_database(self):
        if self._before_build is not None:
            self._before_build()
        self.completed_desktop = self._build_application(
            database=self._database, clock=self._clock,
        )
        self.needs_onboarding = False
        return self.completed_desktop
