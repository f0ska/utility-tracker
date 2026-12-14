from typing import TYPE_CHECKING

from application.onboarding import OnboardingError

if TYPE_CHECKING:
    from application.desktop.interfaces import (
        DesktopBillingWorkflows,
        DesktopPeriodWorkflows,
        DesktopReadWorkflows,
        DesktopWorkflows,
    )
    from application.desktop.workflow import (
        ActionKey,
        ActionTone,
        DesktopWorkflow,
        DesktopWorkflowError,
        RefreshTarget,
        ReminderTone,
        RowRole,
        StatusTone,
        ValidationError,
    )

__all__ = [
    "ActionKey",
    "ActionTone",
    "DesktopWorkflow",
    "DesktopBillingWorkflows",
    "DesktopPeriodWorkflows",
    "DesktopReadWorkflows",
    "DesktopWorkflows",
    "DesktopWorkflowError",
    "RefreshTarget",
    "ReminderTone",
    "RowRole",
    "StatusTone",
    "ValidationError",
    "OnboardingError",
]


def __getattr__(name: str) -> object:
    # Desktop workflows consume the storage ports. Load them only on export access.
    match name:
        case (
            "DesktopBillingWorkflows" | "DesktopPeriodWorkflows"
            | "DesktopReadWorkflows" | "DesktopWorkflows"
        ):
            from application.desktop import interfaces

            return getattr(interfaces, name)
        case (
            "ActionKey" | "ActionTone" | "DesktopWorkflow" | "DesktopWorkflowError"
            | "RefreshTarget" | "ReminderTone" | "RowRole" | "StatusTone" | "ValidationError"
        ):
            from application.desktop import workflow

            return getattr(workflow, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
