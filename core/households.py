"""Immutable household configuration and calendar-month resolution policy."""
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, Mapping, Protocol, TypeVar

from core.catalog import ChargeKind, TariffComponentDefinition
from core.configuration_validation import (
    HouseholdError as HouseholdError,
)
from core.configuration_validation import (
    UtilityConfigurationError,
    _required,
)
from core.configuration_validation import (
    validate_month as validate_month,
)
from core.metering import MeasurementChannel
from core.metering_records import StreamSnapshot
from core.service_catalogue import ServiceTariffPlan, TariffPlan, parse_zone_role
from core.service_presets import ServicePreset

BillingMethod = Literal['metered', 'fixed', 'monthly_amount', 'legacy_quantity']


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
    service_id: str | None = None
    closure_date: date | None = None
    resource_stop: bool = False


class HouseholdArchiveError(HouseholdError):
    """An archive is blocked by a service or unfinished meter collection."""

    def __init__(self, message: str, household_id: str, *, final_month: str | None = None,
                 actionable_month: str | None = None, pending: PendingFinalReading | None = None):
        super().__init__(message)
        self.household_id = household_id
        self.final_month = final_month
        self.actionable_month = actionable_month
        self.pending = pending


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
    starts_on: date | None = None
    ends_on: date | None = None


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


def assert_service_method_compatible(method: BillingMethod, plan: ServiceTariffPlan | None,
                                     provider_id: str, catalog_service_id: str) -> None:
    """Validate a new configuration; historical quantity is never writable."""
    _required(provider_id, catalog_service_id)
    if method == 'legacy_quantity':
        raise UtilityConfigurationError('Quantity configuration requires replacement')
    if method == 'monthly_amount':
        if plan is not None:
            raise UtilityConfigurationError('Monthly amount cannot have a tariff plan')
        return
    if method not in ('metered', 'fixed') or plan is None:
        raise UtilityConfigurationError('Billing method requires a tariff plan')
    if (plan.provider_id, plan.catalog_service_id) != (provider_id, catalog_service_id):
        raise UtilityConfigurationError('Provider, service and tariff ownership disagree')
    kinds = {component.kind for component in plan.components}
    if method == 'metered' and ChargeKind.METERED not in kinds:
        raise UtilityConfigurationError('Metered method requires a metered component')
    if method == 'fixed' and kinds != {ChargeKind.FIXED}:
        raise UtilityConfigurationError('Fixed method requires only fixed components')


@dataclass(frozen=True)
class HouseholdComponentBinding:
    household_id: str
    service_id: str
    component_key: str
    stream_id: str
    channel_id: str


@dataclass(frozen=True)
class MeterCapability:
    """A physical register; role mapping is always an explicit source selection."""
    stream_id: str
    channel_id: str
    unit: str

    def __post_init__(self):
        _required(self.stream_id, self.channel_id, self.unit)


@dataclass(frozen=True)
class MeasurementBinding:
    agreement_id: str
    component_key: str
    role_key: str
    effective_month: str
    sources: tuple[MeterCapability, ...]
    operation: Literal['single', 'SUM'] = 'single'

    def __post_init__(self):
        _required(self.agreement_id, self.component_key, self.role_key)
        validate_month(self.effective_month)
        if self.operation not in ('single', 'SUM'):
            raise UtilityConfigurationError('Unsupported source operation')
        if not self.sources or (self.operation == 'single' and len(self.sources) != 1):
            raise UtilityConfigurationError('Expected one source or a nonempty SUM')
        identities = {(s.stream_id, s.channel_id) for s in self.sources}
        if len(identities) != len(self.sources):
            raise UtilityConfigurationError('Duplicate measurement source')
        if len({s.unit for s in self.sources}) != 1:
            raise UtilityConfigurationError('Incompatible source units')


def assert_measurement_compatible(
    plan: HouseholdPlan | TariffPlan | ServiceTariffPlan,
    bindings: tuple[MeasurementBinding, ...],
    capabilities: tuple[MeterCapability, ...], *, require_all: bool = True,
) -> None:
    """Check unique components and compatible available registers."""
    expected = {c.key: c for c in plan.components if c.kind is ChargeKind.METERED}
    keys = {b.component_key for b in bindings}
    if len(bindings) != len(keys) or keys - expected.keys() or (require_all and keys != expected.keys()):
        raise UtilityConfigurationError('Incomplete or duplicate component bindings')
    if len({(b.agreement_id, b.effective_month) for b in bindings}) > 1:
        raise UtilityConfigurationError('Foreign agreement or mixed configuration month')
    available = {(s.stream_id, s.channel_id): s.unit for s in capabilities}
    if len(available) != len(capabilities):
        raise UtilityConfigurationError('Duplicate available register')
    for binding in bindings:
        component = expected[binding.component_key]
        if binding.role_key != component.channel_key:
            raise UtilityConfigurationError('Wrong tariff measurement role')
        for source in binding.sources:
            if source.unit != component.unit or available.get((source.stream_id, source.channel_id)) != source.unit:
                raise UtilityConfigurationError('Missing or incompatible meter register')


def aggregate_measurement(binding: MeasurementBinding,
                          quantities: Mapping[tuple[str, str], Decimal | None]) -> Decimal | None:
    """Reuse derived source quantities; an absent endpoint makes the whole sum unavailable."""
    result = Decimal(0)
    for source in binding.sources:
        quantity = quantities.get((source.stream_id, source.channel_id))
        if quantity is None:
            return None
        if not quantity.is_finite() or quantity < 0:
            raise UtilityConfigurationError('Consumption must be finite and nonnegative')
        result += quantity
    return result


@dataclass(frozen=True)
class ResolvedService:
    service: HouseholdService
    assignment: ServiceAssignment
    activity: ServiceActivity
    plan: HouseholdPlan | None
    bindings: tuple[HouseholdComponentBinding, ...]
    measurement_bindings: tuple[MeasurementBinding, ...] | None = None
    effective_catalog_service_id: str | None = None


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


@dataclass(frozen=True)
class PhysicalMeter:
    identity: str
    resource: str | None
    channels: tuple[tuple[str, MeterCapability], ...]


@dataclass(frozen=True)
class MeterGroup:
    resource: str
    identity: str
    components: tuple[tuple[str, str, str, str], ...]


def meter_groups(plan: ServiceTariffPlan) -> tuple[MeterGroup, ...]:
    return meter_requirement_groups(plan.components, plan.catalog_service_id)


def meter_requirement_groups(
    definitions: tuple[TariffComponentDefinition, ...], catalogue_id: str | None,
) -> tuple[MeterGroup, ...]:
    groups: dict[str, list[tuple[str, str, str, str]]] = {}
    for component in definitions:
        if component.kind is not ChargeKind.METERED:
            continue
        role = component.channel_key
        if catalogue_id is None or role is None:
            raise HouseholdError('Вкажіть послугу та зону тарифу.')
        group, number = parse_zone_role(role)
        groups.setdefault(group, []).append((component.key, role, str(number), component.unit))
    if not groups:
        return ()
    assert catalogue_id is not None
    result = tuple(MeterGroup(catalogue_id, group, tuple(components)) for group, components in groups.items())
    for group in result:
        validate_physical_meter_group(group)
    return result


def validate_physical_meter_group(group: MeterGroup) -> None:
    zones = {number for _, _, number, _ in group.components}
    if not zones or zones != {str(number) for number in range(1, len(zones) + 1)}:
        raise HouseholdError('Номери зон у групі мають бути послідовними від 1.')


def match_meter_group(group: MeterGroup, meter: PhysicalMeter) -> tuple[MeterCapability, ...] | None:
    zones = {number for _, _, number, _ in group.components}
    capabilities = dict(meter.channels)
    if meter.resource != group.resource or len(meter.channels) != len(zones) or capabilities.keys() != zones:
        return None
    return tuple(capabilities[number] for _, _, number, _ in group.components)


def imported_register_number(role: str) -> str | None:
    return {'main': '1', 'night': '1', 'day': '2'}.get(role)


def catalogue_registers(zone_count: int) -> tuple[MeasurementChannel, ...]:
    if type(zone_count) is not int or zone_count < 1:
        raise HouseholdError('Вкажіть додатну кількість зон.')
    return tuple(MeasurementChannel(str(number), str(number), '—') for number in range(1, zone_count + 1))


def meter_group_options(
    plan: ServiceTariffPlan, meters: tuple[PhysicalMeter, ...],
    retained: tuple[MeasurementBinding, ...] = (),
) -> tuple[tuple[MeterGroup, dict[tuple[str, ...], tuple[tuple[MeterCapability, ...], ...]]], ...]:
    by_stream = {meter.channels[0][1].stream_id: meter for meter in meters if meter.channels}
    populated = []
    for group in meter_groups(plan):
        options = {}
        for meter in meters:
            match = match_meter_group(group, meter)
            if match is not None:
                options[meter.identity,] = tuple((capability,) for capability in match)
        for previous in retained:
            if previous.operation != 'SUM':
                continue
            members = tuple(by_stream.get(source.stream_id) for source in previous.sources)
            eligible = tuple(member for member in members if member is not None)
            if len(eligible) != len(members):
                continue
            matches = [match_meter_group(group, member) for member in eligible]
            if any(match is None for match in matches):
                continue
            mapped = tuple(zip(*(match for match in matches if match is not None), strict=True))
            if any(set(sources) == set(previous.sources) for sources in mapped):
                options[tuple(member.identity for member in eligible)] = mapped
        populated.append((group, options))
    return tuple(populated)


def has_distinct_meter_choices(options: tuple[tuple[tuple[str, ...], ...], ...]) -> bool:
    """Check that each group can select its own installation."""
    if len(options) == 1:
        # An unresolved legacy water role can retain a SUM as its sole choice.
        return bool(options[0])
    assigned: dict[str, int] = {}

    def assign(group: int, visited: set[str]) -> bool:
        # Every SUM member of a multi-group tariff is also a single-meter option.
        for identities in options[group]:
            if len(identities) != 1 or identities[0] in visited:
                continue
            identity = identities[0]
            visited.add(identity)
            if identity not in assigned or assign(assigned[identity], visited):
                assigned[identity] = group
                return True
        return False

    return all(assign(group, set()) for group in range(len(options)))


def physical_binding_operation(
    members: tuple[MeterCapability, ...], retained: tuple[MeasurementBinding, ...],
) -> Literal['single', 'SUM']:
    if len(members) > 1 or any(binding.operation == 'SUM' and set(binding.sources) == set(members)
                               for binding in retained):
        return 'SUM'
    return 'single'

def physical_meter(
    identity: str, resource: str | None, installed: bool, opening_month: str,
    snapshot: StreamSnapshot, household_id: str, month: str,
) -> PhysicalMeter | None:
    if not installed or opening_month > month or snapshot.stream.household_id != household_id:
        return None
    stream = snapshot.stream
    return PhysicalMeter(identity, resource, tuple(
        (channel.role,
         MeterCapability(stream.stream_id, channel.channel_id, channel.unit))
        for channel in stream.channels
    ))
