"""Framework-neutral first-run configuration command and state."""
from dataclasses import dataclass

from core.service_presets import BUILT_IN_PRESETS, PresetRegistry


class OnboardingError(ValueError):
    pass


@dataclass(frozen=True)
class OnboardingState:
    presets: tuple
    helper: str = "Почніть із показників за попередній місяць."


@dataclass(frozen=True)
class CompleteInitialConfiguration:
    selected_keys: tuple[str, ...]
    accounts: dict[str, str]


class OnboardingWorkflow:
    def __init__(self, provisioning, registry: PresetRegistry = BUILT_IN_PRESETS):
        self._provisioning = provisioning
        self._registry = registry

    def state(self) -> OnboardingState:
        return OnboardingState(self._registry.all())

    def complete(self, command: CompleteInitialConfiguration):
        selected = tuple(dict.fromkeys(command.selected_keys))
        if not selected:
            raise OnboardingError("Оберіть хоча б одну послугу")
        unknown = set(selected) - {preset.key for preset in self._registry.all()}
        if unknown:
            raise OnboardingError("Обрано невідому послугу")
        clean_accounts = {}
        selected_accounts = {self._registry.get(key).account_key for key in selected}
        for account_key, value in command.accounts.items():
            if account_key not in selected_accounts:
                raise OnboardingError("Особовий рахунок належить необраній послузі")
            clean_accounts[account_key] = value.strip()
        return self._provisioning.complete(selected, clean_accounts, self._registry)
