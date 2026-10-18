from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from application.composition import (
        DesktopApplication as DesktopApplication,
    )
    from application.composition import (
        build_desktop_application as build_desktop_application,
    )
    from application.composition import (
        build_desktop_workflow as build_desktop_workflow,
    )


from application.desktop_interfaces import (
    DesktopBillingWorkflows,
    DesktopPeriodWorkflows,
    DesktopReadWorkflows,
    DesktopSettingsWorkflows,
    DesktopWorkflows,
)
from application.desktop_workflow import (
    ActionKey,
    ActionTone,
    DesktopWorkflow,
    DesktopWorkflowError,
    RecalculationRequest,
    RefreshTarget,
    ReminderTone,
    RowRole,
    StatusTone,
    ValidationError,
)
from application.onboarding import (
    CompleteInitialConfiguration,
    OnboardingError,
    OnboardingState,
    OnboardingWorkflow,
)


def __getattr__(name: str):
    if name in ("DesktopApplication", "build_desktop_application", "build_desktop_workflow"):
        from application import composition
        value = getattr(composition, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ActionKey",
    "ActionTone",
    "DesktopApplication", "DesktopWorkflow",
    "DesktopBillingWorkflows",
    "DesktopPeriodWorkflows",
    "DesktopReadWorkflows",
    "DesktopSettingsWorkflows",
    "DesktopWorkflows",
    "DesktopWorkflowError",
    "RefreshTarget",
    "RecalculationRequest",
    "ReminderTone",
    "RowRole",
    "StatusTone",
    "ValidationError",
    "build_desktop_application",
    "build_desktop_workflow",
    "CompleteInitialConfiguration", "OnboardingError", "OnboardingState",
    "OnboardingWorkflow",
]
