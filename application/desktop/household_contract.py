"""Retained household configuration commands capture selection and revision."""
from dataclasses import dataclass, field
from decimal import Decimal

from application.catalogue_storage import UtilityCataloguePreparation
from application.household_storage import (
    AccountReplacementState,
    HouseholdMeterCreationPreparation,
    HouseholdMeterPreparation,
    HouseholdPeriodEditor,
    HouseholdResumePreparation,
    HouseholdTerminalPreparation,
    NewPaymentAccount,
    UtilityConfigurationPreparation,
)
from application.household_storage import (
    AccountServiceUse as AccountServiceUse,
)
from core.households import (
    HouseholdAccount,
    HouseholdContext,
    HouseholdPlan,
    HouseholdService,
)
from core.metering_records import SupplierAccount
from core.period_workflow import NamedValue


@dataclass(frozen=True)
class AccountCorrectionForm:
    context: HouseholdContext
    account: HouseholdAccount
    supplier_account: SupplierAccount | None
    uses: tuple[AccountServiceUse, ...]
    active_uses: tuple[AccountServiceUse, ...]


@dataclass(frozen=True)
class AccountReplacementPreview:
    context: HouseholdContext
    service: HouseholdService
    effective_month: str
    next_assignment_month: str | None
    old_account: HouseholdAccount
    target: HouseholdAccount | NewPaymentAccount
    _state: AccountReplacementState = field(repr=False)



@dataclass(frozen=True)
class HouseholdAssignmentForm:
    context: HouseholdContext
    service_id: str
    effective_month: str
    expected_revision: int
    account_id: str
    plan_id: str
    submission_supplier_account_id: str | None = None


@dataclass(frozen=True)
class HouseholdActivityForm:
    context: HouseholdContext
    service_id: str
    effective_month: str
    expected_revision: int
    active: bool


@dataclass(frozen=True)
class HouseholdTerminalForm:
    context: HouseholdContext
    preparation: HouseholdTerminalPreparation


@dataclass(frozen=True)
class HouseholdMonthForm:
    context: HouseholdContext
    editor: HouseholdPeriodEditor
    amend: bool = False


@dataclass(frozen=True)
class HouseholdMeterForm:
    context: HouseholdContext
    preparation: HouseholdMeterPreparation


@dataclass(frozen=True)
class HouseholdResumeForm:
    context: HouseholdContext
    preparation: HouseholdResumePreparation


@dataclass(frozen=True)
class SharedRateEdit:
    component_key: str
    effective_from: str
    value: Decimal | None


@dataclass(frozen=True)
class SharedPlanForm:
    context: HouseholdContext
    plan: HouseholdPlan


@dataclass(frozen=True)
class SharedPlanPreview:
    context: HouseholdContext
    token: str
    plan_id: str
    trusted_month: str
    attached: tuple[tuple[str, str, str, str], ...]
    eligible: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class HouseholdDefaultsForm:
    context: HouseholdContext
    service_id: str
    expected_revision: int
    values: tuple[NamedValue, ...]


@dataclass(frozen=True)
class HouseholdUtilityForm:
    context: HouseholdContext
    preparation: UtilityConfigurationPreparation


@dataclass(frozen=True)
class UtilityCatalogueForm:
    preparation: UtilityCataloguePreparation


@dataclass(frozen=True)
class HouseholdMeterCreationForm:
    context: HouseholdContext
    preparation: HouseholdMeterCreationPreparation
