"""Import-safe startup decision for the GTK adapter."""
import os

from adapters.onboarding_sqlite import SQLiteInitialConfiguration
from application.onboarding import OnboardingWorkflow


class GtkStartupCoordinator:
    """Defers ordinary composition until an absent target is configured."""
    def __init__(
        self, database, build_application, provisioning_factory=SQLiteInitialConfiguration,
        before_build=None,
    ):
        self._database = database
        self._build_application = build_application
        self._provisioning_factory = provisioning_factory
        self._before_build = before_build
        self.needs_onboarding = database is not None and not os.path.lexists(database)
        self._onboarding = None
        self.completed_desktop = None

    def desktop(self):
        if self.needs_onboarding:
            return None
        return self._build_application(database=self._database)

    def onboarding(self):
        if not self.needs_onboarding:
            raise RuntimeError("Initial configuration is not required")
        if self._onboarding is None:
            self._onboarding = OnboardingWorkflow(self._provisioning_factory(self._database))
        return self

    def state(self):
        if self._onboarding is None:
            self._onboarding = OnboardingWorkflow(self._provisioning_factory(self._database))
        return self._onboarding.state()

    def complete(self, command):
        if self._onboarding is None:
            self._onboarding = OnboardingWorkflow(self._provisioning_factory(self._database))
        self._onboarding.complete(command)
        if self._before_build is not None:
            self._before_build()
        self.completed_desktop = self._build_application(database=self._database)
        self.needs_onboarding = False
        return self.completed_desktop
