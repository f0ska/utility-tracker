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


@dataclass(frozen=True)
class HouseholdInitialService:
    preset_key: str
    title: str
    account_number: str = ''
    rates: tuple[tuple[str, str], ...] = ()
    opening_values: tuple[tuple[str, str], ...] | None = None


@dataclass(frozen=True)
class CompleteHouseholdConfiguration:
    name: str
    address: str
    effective_month: str
    services: tuple[HouseholdInitialService, ...]


@dataclass(frozen=True)
class HouseholdOnboardingState(OnboardingState):
    household_setup: bool = True
    helper: str = 'Додайте окремі названі послуги. Старі записи не переносяться. Початкові показники не створюють борг або оплату.'


class HouseholdOnboardingWorkflow:
    def __init__(self, provisioning, registry: PresetRegistry = BUILT_IN_PRESETS):
        self._provisioning = provisioning
        self._registry = registry

    def state(self) -> HouseholdOnboardingState:
        return HouseholdOnboardingState(self._registry.all())

    def complete(self, command: CompleteHouseholdConfiguration):
        from decimal import Decimal, InvalidOperation

        from core.households import validate_month

        if not command.name.strip() or not command.services:
            raise OnboardingError('Вкажіть назву оселі та додайте хоча б одну послугу')
        try:
            validate_month(command.effective_month)
            for service in command.services:
                preset = self._registry.get(service.preset_key)
                if not service.title.strip():
                    raise OnboardingError('Вкажіть назву кожної послуги')
                if len(dict(service.rates)) != len(service.rates) or set(dict(service.rates)) != {c.key for c in preset.components}:
                    raise OnboardingError('Вкажіть ставки всіх складових тарифу')
                values = [v for _, v in service.rates]
                if service.opening_values is not None:
                    if len(dict(service.opening_values)) != len(service.opening_values) or set(dict(service.opening_values)) != {c.key for c in preset.channels}:
                        raise OnboardingError('Вкажіть усі початкові показники')
                    values += [v for _, v in service.opening_values]
                if any(not Decimal(v).is_finite() or Decimal(v) < 0 for v in values):
                    raise OnboardingError('Суми та показники мають бути невід’ємними числами')
        except (ValueError, InvalidOperation) as error:
            raise OnboardingError(str(error)) from error
        return self._provisioning.complete(command, {}, self._registry)
