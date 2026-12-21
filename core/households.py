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
from core.metering_records import StreamSnapshot
from core.service_catalogue import ServiceTariffPlan, TariffPlan
from core.service_presets import BUILT_IN_PRESETS, ServicePreset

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


METER_RESOURCES = ('electricity', 'gas', 'water', 'custom')
REGISTER_PURPOSES = ('main', 'day', 'night')


def meter_resource(service_type: str | None) -> str | None:
    return {'cold_water': 'water', 'water': 'water', 'gas': 'gas',
            'electricity': 'electricity', 'custom': 'custom'}.get(service_type or '')


def meter_register_purposes(resource: str, count: int) -> tuple[str, ...]:
    if count == 1:
        return ('main',)
    if resource == 'electricity' and count == 2:
        return ('night', 'day')
    return tuple(str(index) for index in range(1, count + 1))


def physical_role_key(resource: str, group: str, purpose: str) -> str:
    if (resource not in METER_RESOURCES or not group.strip() or ':' in group
            or not (purpose in REGISTER_PURPOSES or purpose.isascii() and purpose.isdecimal()
                    and purpose.lstrip('0') == purpose)):
        raise HouseholdError('Вкажіть ресурс, групу лічильника та призначення регістра.')
    return f'{resource}:{group.strip()}:{purpose}'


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


def meter_groups(plan: ServiceTariffPlan, *, retain_legacy_water: bool = False) -> tuple[MeterGroup, ...]:
    return meter_requirement_groups(plan.components, plan.catalog_service_id,
                                    retain_legacy_water=retain_legacy_water)


def meter_requirement_groups(
    definitions: tuple[TariffComponentDefinition, ...], catalogue_id: str | None, *,
    retain_legacy_water: bool = False,
) -> tuple[MeterGroup, ...]:
    groups: dict[str, tuple[str, list[tuple[str, str, str, str]]]] = {}
    for component in definitions:
        if component.kind is not ChargeKind.METERED:
            continue
        role = component.channel_key
        assert role is not None
        catalogue_resource = meter_resource(catalogue_id)
        if catalogue_id == 'heat' and component.unit == 'Гкал':
            catalogue_resource = 'custom'
        if ':' in role:
            try:
                resource, group, purpose = role.split(':')
                if physical_role_key(resource, group, purpose) != role:
                    raise HouseholdError('Невідоме призначення регістра тарифу.')
            except ValueError as error:
                raise HouseholdError('Невідоме призначення регістра тарифу.') from error
            if catalogue_resource is not None and catalogue_resource != resource:
                raise HouseholdError('Суперечливий ресурс тарифу.')
        else:
            group = ''
            purpose = role
            role_resource = meter_resource(role)
            if role in ('day', 'night'):
                role_resource = 'electricity'
            if role == 'heat' and component.unit == 'Гкал':
                role_resource = 'custom'
            if role_resource and catalogue_resource and role_resource != catalogue_resource:
                raise HouseholdError('Суперечливий ресурс тарифу.')
            resource = role_resource or catalogue_resource
            if resource is None and retain_legacy_water and role == 'volume':
                resource = 'water'
            if resource is None:
                raise HouseholdError('Ресурс тарифу не визначено.')
            if role in (*METER_RESOURCES, 'cold_water', 'heat', 'volume'):
                purpose = 'main'
        previous, components = groups.setdefault(group, (resource, []))
        if resource != previous:
            raise HouseholdError('Група лічильника містить різні ресурси.')
        components.append((component.key, role, purpose, component.unit))
    result = tuple(MeterGroup(resource, group, tuple(components))
                   for group, (resource, components) in groups.items())
    for group in result:
        if group.identity:
            validate_physical_meter_group(group)
    return result


def validate_physical_meter_group(group: MeterGroup) -> None:
    units_by_purpose: dict[str, set[str]] = {}
    for _, _, purpose, unit in group.components:
        units_by_purpose.setdefault(purpose, set()).add(unit)
    purposes = set(units_by_purpose)
    supported = (
        purposes == {'main'}
        or (group.resource == 'electricity' and purposes <= {'day', 'night'})
        or all(purpose.isdecimal() for purpose in purposes)
    )
    if not supported:
        raise HouseholdError('Група тарифу містить несумісні призначення регістрів.')
    if group.resource != 'custom':
        expected_unit = BUILT_IN_PRESETS.get(group.resource).channels[0].unit
        if any(units != {expected_unit} for units in units_by_purpose.values()):
            raise HouseholdError('Одиниця вимірювання не відповідає ресурсу лічильника.')
    elif any(len(units) != 1 for units in units_by_purpose.values()):
        raise HouseholdError('Один регістр повинен мати однакову одиницю вимірювання.')


def match_meter_group(group: MeterGroup, meter: PhysicalMeter) -> tuple[MeterCapability, ...] | None:
    if meter.resource != group.resource:
        return None
    matches = []
    for _, _, purpose, unit in group.components:
        channels = [capability for role, capability in meter.channels if role == purpose and capability.unit == unit]
        if len(channels) != 1 or (purpose == 'main' and len(meter.channels) != 1):
            return None
        matches.append(channels[0])
    return tuple(matches)


def is_ordinal_register(role: str) -> bool:
    return role.isascii() and role.isdecimal() and role.lstrip('0') == role


def existing_meter_groups(
    definitions: tuple[TariffComponentDefinition, ...], catalogue_id: str,
    bindings: tuple[MeasurementBinding, ...], meters: tuple[PhysicalMeter, ...],
) -> tuple[MeterGroup, ...]:
    metered = tuple(c for c in definitions if c.kind is ChargeKind.METERED)
    catalogue_resource = meter_resource(catalogue_id)
    legacy_volume = (len(metered) == 1 and metered[0].channel_key == 'volume'
                     and catalogue_resource is None
                     and (catalogue_id, metered[0].unit) != ('heat', 'Гкал'))
    if not legacy_volume and not all(is_ordinal_register(c.channel_key or '') for c in metered):
        return meter_requirement_groups(definitions, catalogue_id)
    if not metered:
        return ()

    by_component = {binding.component_key: binding for binding in bindings}
    evidence: dict[MeterCapability, set[tuple[str, str]]] = {}
    for meter in meters:
        if meter.resource is not None:
            for purpose, source in meter.channels:
                if sum(role == purpose for role, _ in meter.channels) == 1 and (
                    purpose != 'main' or len(meter.channels) == 1
                ):
                    evidence.setdefault(source, set()).add((meter.resource, purpose))
    components = []
    resource = None
    streams = None
    for component in metered:
        binding = by_component.get(component.key)
        if binding is None or binding.role_key != component.channel_key:
            return ()
        matches = tuple(evidence.get(source, set()) for source in binding.sources)
        if any(len(match) != 1 for match in matches) or any(
            source.unit != component.unit for source in binding.sources
        ):
            return ()
        traits = set().union(*matches)
        if len(traits) != 1:
            return ()
        (kind, purpose), = traits
        selected = {source.stream_id for source in binding.sources}
        known_resource = 'custom' if (catalogue_id, component.unit) == ('heat', 'Гкал') else catalogue_resource
        if (len(selected) != len(binding.sources)
                or known_resource not in (None, kind)
                or resource not in (None, kind)
                or streams is not None and streams != selected
                or legacy_volume and (kind, purpose) != ('water', 'main')):
            return ()
        resource, streams = kind, selected
        components.append((component.key, binding.role_key, purpose, component.unit))
    assert resource is not None
    return (MeterGroup(resource, '', tuple(components)),)


def retained_ordinal_meter_option(
    plan: ServiceTariffPlan, meters: tuple[PhysicalMeter, ...],
    retained: tuple[MeasurementBinding, ...], previous_plan: ServiceTariffPlan | None,
) -> tuple[MeterGroup, tuple[str, ...], tuple[MeterCapability, ...]] | None:
    if (previous_plan is None or previous_plan.catalog_service_id != plan.catalog_service_id
            or previous_plan.provider_id == plan.provider_id
            or len(previous_plan.measurement_roles) != 1 or len(retained) != 1):
        return None
    current, = retained
    previous_role, = previous_plan.measurement_roles
    components = tuple(c for c in plan.components if c.kind is ChargeKind.METERED)
    if len(components) != 1 or current.role_key != previous_role.role_key:
        return None
    component, = components
    role = component.channel_key
    if role is None or not is_ordinal_register(role) or component.unit != previous_role.unit:
        return None
    candidates = {meter.channels[0][1]: meter for meter in meters
                  if len(meter.channels) == 1 and meter.channels[0][0] == 'main'}
    members = tuple(candidates[source] for source in current.sources if source in candidates)
    resources = {meter.resource for meter in members}
    if (len(members) != len(current.sources) or len(resources) != 1
            or any(source.unit != component.unit for source in current.sources)):
        return None
    resource, = resources
    if resource not in METER_RESOURCES:
        return None
    assert resource is not None
    catalogue_resource = meter_resource(plan.catalog_service_id)
    if catalogue_resource is not None and catalogue_resource != resource:
        return None
    if not is_ordinal_register(previous_role.role_key):
        try:
            groups = meter_groups(previous_plan, retain_legacy_water=resource == 'water')
        except HouseholdError:
            return None
        if len(groups) != 1 or any(
            match_meter_group(groups[0], meter) != (source,)
            for meter, source in zip(members, current.sources, strict=True)
        ):
            return None
    return (MeterGroup(resource, '', ((component.key, role, 'main', component.unit),)),
            tuple(meter.identity for meter in members), current.sources)


def meter_group_options(
    plan: ServiceTariffPlan, meters: tuple[PhysicalMeter, ...],
    retained: tuple[MeasurementBinding, ...] = (),
    *, previous_plan: ServiceTariffPlan | None = None,
) -> tuple[tuple[MeterGroup, dict[tuple[str, ...], tuple[tuple[MeterCapability, ...], ...]]], ...]:
    ordinal = retained_ordinal_meter_option(plan, meters, retained, previous_plan)
    if ordinal is not None:
        group, identities, sources = ordinal
        return ((group, {identities: (sources,)}),)
    legacy_water = (len(plan.measurement_roles) == 1 and plan.measurement_roles[0].role_key == 'volume'
                    and any(binding.role_key in ('volume', 'water', 'main') for binding in retained))
    groups = meter_groups(plan, retain_legacy_water=legacy_water)
    by_stream = {meter.channels[0][1].stream_id: meter for meter in meters if meter.channels}
    populated = []
    for group in groups:
        options = {}
        if not legacy_water or meter_resource(plan.catalog_service_id):
            for meter in meters:
                match = match_meter_group(group, meter)
                if match is not None:
                    options[meter.identity,] = tuple((capability,) for capability in match)
        for previous in retained:
            if previous.operation != 'SUM' and not legacy_water:
                continue
            members = tuple(by_stream.get(source.stream_id) for source in previous.sources)
            if not members or any(member is None for member in members):
                continue
            eligible = tuple(member for member in members if member is not None)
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
        ('main' if resource == 'electricity' and len(stream.channels) == 1
         and channel.channel_id == channel.role == '1' else channel.role,
         MeterCapability(stream.stream_id, channel.channel_id, channel.unit))
        for channel in stream.channels
    ))
