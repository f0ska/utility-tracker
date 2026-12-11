"""Immutable household configuration and calendar-month resolution policy."""
import json
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal, Protocol, TypeVar

if TYPE_CHECKING:
    from core.utility_configuration import MeasurementBinding

from core.catalog import ChargeKind, TariffComponentDefinition
from core.service_presets import ServicePreset

BillingMethod = Literal['metered', 'fixed', 'monthly_amount', 'legacy_quantity']


class HouseholdError(ValueError):
    """Invalid or incomplete household configuration."""


class HouseholdConflictError(HouseholdError):
    """A retained configuration revision is stale."""


@dataclass(frozen=True)
class PendingFinalReading:
    household_id: str
    stream_id: str
    episode_id: str
    stream_revision: int
    month: str
    actionable: bool


class HouseholdArchiveError(HouseholdError):
    """An archive is blocked by a service or unfinished meter collection."""

    def __init__(self, message: str, household_id: str, *, final_month: str | None = None,
                 actionable_month: str | None = None, pending: PendingFinalReading | None = None):
        super().__init__(message)
        self.household_id = household_id
        self.final_month = final_month
        self.actionable_month = actionable_month
        self.pending = pending


def validate_month(month: str) -> str:
    try:
        if len(month) != 7 or month[4] != '-' or not month[:4].isdigit() or not month[5:].isdigit():
            raise ValueError
        date(int(month[:4]), int(month[5:]), 1)
    except (ValueError, TypeError) as error:
        raise HouseholdError('Expected a valid calendar month YYYY-MM') from error
    return month


def next_month(month: str) -> str:
    validate_month(month)
    year, number = map(int, month.split('-'))
    if number == 12:
        year, number = year + 1, 1
    else:
        number += 1
    return validate_month(f'{year:04d}-{number:02d}')


@dataclass(frozen=True)
class HouseholdContext:
    workspace_kind: Literal['neutral', 'household']
    household_id: str | None
    selection_generation: int

    def __post_init__(self):
        if self.workspace_kind not in ('neutral', 'household') or self.selection_generation < 0:
            raise HouseholdError('Invalid workspace context')
        if (self.workspace_kind == 'household') != bool(self.household_id):
            raise HouseholdError('Workspace and household identity disagree')


@dataclass(frozen=True)
class HouseholdService:
    service_id: str
    household_id: str
    preset_key: str | None
    preset_version: int | None
    title: str
    sort_order: int = 0
    revision: int = 0
    # Null only for unresolved imported/legacy subscriptions.
    catalog_service_id: str | None = None


@dataclass(frozen=True)
class HouseholdAccount:
    account_id: str
    household_id: str
    title: str
    supplier_account_id: str | None = None
    revision: int = 0


@dataclass(frozen=True)
class HouseholdPlan:
    plan_id: str
    name: str
    structure_signature: str
    components: tuple[TariffComponentDefinition, ...]
    supplier_id: str | None = None
    revision: int = 0


@dataclass(frozen=True)
class ServiceAssignment:
    household_id: str
    service_id: str
    effective_month: str
    account_id: str
    plan_id: str | None
    submission_supplier_account_id: str | None = None
    revision: int = 0
    # None denotes an unresolved historical compatibility assignment.
    billing_method: BillingMethod | None = None
    provider_id: str | None = None

    def __post_init__(self):
        validate_month(self.effective_month)
        if self.billing_method not in (None, 'metered', 'fixed', 'monthly_amount', 'legacy_quantity'):
            raise HouseholdError('Unsupported billing method')


@dataclass(frozen=True)
class ServiceActivity:
    household_id: str
    service_id: str
    effective_month: str
    active: bool
    revision: int = 0

    def __post_init__(self):
        validate_month(self.effective_month)


@dataclass(frozen=True)
class HouseholdComponentBinding:
    household_id: str
    service_id: str
    component_key: str
    stream_id: str
    channel_id: str


@dataclass(frozen=True)
class ResolvedService:
    service: HouseholdService
    assignment: ServiceAssignment
    activity: ServiceActivity
    plan: HouseholdPlan | None
    bindings: tuple[HouseholdComponentBinding, ...]
    measurement_bindings: tuple["MeasurementBinding", ...] | None = None


class _Effective(Protocol):
    @property
    def household_id(self) -> str: ...

    @property
    def service_id(self) -> str: ...

    @property
    def effective_month(self) -> str: ...


_E = TypeVar('_E', bound=_Effective)


def resolve_effective(events: tuple[_E, ...], household_id: str, service_id: str, month: str) -> _E:
    validate_month(month)
    seen: set[str] = set()
    eligible: list[_E] = []
    for event in events:
        validate_month(event.effective_month)
        if (event.household_id, event.service_id) != (household_id, service_id):
            raise HouseholdError('Foreign service history')
        if event.effective_month in seen:
            raise HouseholdError('Contradictory effective history')
        seen.add(event.effective_month)
        if event.effective_month <= month:
            eligible.append(event)
    if not eligible:
        raise HouseholdError('No configuration at requested month')
    return max(eligible, key=lambda event: event.effective_month)


def preset_structure_signature(preset: ServicePreset) -> str:
    """Canonical structure includes channel roles/units, never prices or labels."""
    return json.dumps({
        'channels': sorted((c.key, c.unit) for c in preset.channels),
        'components': sorted((c.key, c.charge_kind, c.unit, c.channel_key) for c in preset.components),
    }, sort_keys=True, separators=(',', ':'))


def assert_plan_compatible(preset: ServicePreset, plan: HouseholdPlan) -> None:
    if plan.structure_signature != preset_structure_signature(preset):
        raise HouseholdError('Plan measurement structure is incompatible with preset')
    channels = {channel.key: channel for channel in preset.channels}
    expected = {(c.key, c.charge_kind, c.unit, c.channel_key) for c in preset.components}
    actual = {(c.key, c.kind.value, c.unit, c.channel_key) for c in plan.components}
    if len(plan.components) != len(expected) or actual != expected:
        raise HouseholdError('Plan structure is incompatible with preset')
    for component in plan.components:
        if component.kind is ChargeKind.METERED and component.channel_key not in channels:
            raise HouseholdError('Missing measurement role')


def resolve_service(service: HouseholdService, month: str, assignments: tuple[ServiceAssignment, ...],
                    activity: tuple[ServiceActivity, ...], plan: HouseholdPlan,
                    bindings: tuple[HouseholdComponentBinding, ...], preset: ServicePreset) -> ResolvedService:
    if (service.preset_key, service.preset_version) != (preset.key, preset.version):
        raise HouseholdError('Unsupported preset identity')
    assignment = resolve_effective(assignments, service.household_id, service.service_id, month)
    state = resolve_effective(activity, service.household_id, service.service_id, month)
    if assignment.plan_id != plan.plan_id:
        raise HouseholdError('Assignment requires another plan')
    assert_plan_compatible(preset, plan)
    expected = {c.key for c in plan.components if c.kind is ChargeKind.METERED}
    if len(bindings) != len(expected) or {b.component_key for b in bindings} != expected:
        raise HouseholdError('Incomplete component bindings')
    if any((b.household_id, b.service_id) != (service.household_id, service.service_id) for b in bindings):
        raise HouseholdError('Foreign component binding')
    return ResolvedService(service, assignment, state, plan, bindings)


@dataclass(frozen=True)
class HouseholdConnection:
    """Household grouping; separate agreements retain independent payment ownership."""
    connection_id: str
    household_id: str
    service_type_id: str
    title: str
    revision: int = 0


@dataclass(frozen=True)
class BillingAgreement:
    """Dated configuration attached to a stable legacy service/agreement identity."""
    agreement_id: str
    connection_id: str
    offering_id: str
    plan_id: str
    account_id: str
    effective_month: str
    active: bool = True
    revision: int = 0

    def __post_init__(self):
        validate_month(self.effective_month)
        if not all((self.agreement_id, self.connection_id, self.offering_id, self.plan_id, self.account_id)):
            raise HouseholdError('Incomplete billing agreement identity')
        if self.revision < 0:
            raise HouseholdError('Invalid agreement revision')
