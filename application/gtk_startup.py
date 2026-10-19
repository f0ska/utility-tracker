"""Import-safe startup decision for the GTK adapter."""
import os

from adapters.onboarding_sqlite import (
    SQLiteHouseholdInitialConfiguration,
    SQLiteInitialConfiguration,
)
from application.composition import kyiv_clock
from application.onboarding import HouseholdOnboardingWorkflow, OnboardingWorkflow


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
        if self._before_build is not None:
            self._before_build()
        self.completed_desktop = self._build_application(
            database=self._database, clock=self._clock,
        )
        self.needs_onboarding = False
        return self.completed_desktop
