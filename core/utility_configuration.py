"""Pure global catalogue, tariff requirements and explicit measurement policy.

Legacy presets remain templates. These records never infer provider ownership,
register semantics, units or missing consumption from a preset or display label.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Mapping

from core.catalog import ChargeKind, TariffComponentDefinition
from core.households import BillingMethod, HouseholdError, HouseholdPlan, validate_month
from core.metering_records import Supplier

Provider = Supplier
MeasurementKind = Literal['energy', 'volume', 'count', 'none']


class UtilityConfigurationError(HouseholdError):
    """Invalid catalogue configuration or incompatible measurement sources."""


def _required(*values: str) -> None:
    if any(not value.strip() for value in values):
        raise UtilityConfigurationError('Identity, title and unit must be nonempty')


def _revision(value: int) -> None:
    if value < 0:
        raise UtilityConfigurationError('Revision must be nonnegative')


@dataclass(frozen=True)
class CatalogService:
    """A globally shared selectable service, independent of households."""
    catalog_service_id: str
    title: str
    revision: int = 0
    archived: bool = False

    def __post_init__(self):
        _required(self.catalog_service_id, self.title)
        _revision(self.revision)


@dataclass(frozen=True)
class ProviderService:
    """A provider's availability for a shared catalogue service."""
    provider_id: str
    catalog_service_id: str
    active: bool = True
    revision: int = 0

    def __post_init__(self):
        _required(self.provider_id, self.catalog_service_id)
        _revision(self.revision)


@dataclass(frozen=True)
class ProviderCutoff:
    provider_id: str
    catalog_service_id: str | None
    cutoff_month: str

    def __post_init__(self):
        _required(self.provider_id)
        if self.catalog_service_id is not None:
            _required(self.catalog_service_id)
        month = validate_month(self.cutoff_month)
        if not month.isascii() or month == '0001-01':
            raise UtilityConfigurationError('Cutoff requires a representable preceding calendar month')


def effective_provider_cutoff(cutoffs: tuple[ProviderCutoff, ...], provider_id: str,
                              catalog_service_id: str) -> str | None:
    return min((cutoff.cutoff_month for cutoff in cutoffs
                if cutoff.provider_id == provider_id
                and cutoff.catalog_service_id in (None, catalog_service_id)), default=None)


@dataclass(frozen=True)
class ServiceType:
    service_type_id: str
    title: str
    measurement_kind: MeasurementKind
    revision: int = 0
    archived: bool = False

    def __post_init__(self):
        _required(self.service_type_id, self.title)
        _revision(self.revision)
        if self.measurement_kind not in ('energy', 'volume', 'count', 'none'):
            raise UtilityConfigurationError('Unsupported measurement kind')


@dataclass(frozen=True)
class ProviderOffering:
    offering_id: str
    provider_id: str
    service_type_id: str
    revision: int = 0
    active: bool = True

    def __post_init__(self):
        _required(self.offering_id, self.provider_id, self.service_type_id)
        _revision(self.revision)


@dataclass(frozen=True)
class TariffMeasurementRole:
    role_key: str
    title: str
    unit: str

    def __post_init__(self):
        _required(self.role_key, self.title, self.unit)


@dataclass(frozen=True)
class TariffPlan:
    plan_id: str
    offering_id: str
    name: str
    components: tuple[TariffComponentDefinition, ...]
    measurement_roles: tuple[TariffMeasurementRole, ...] = ()
    revision: int = 0

    def __post_init__(self):
        _required(self.plan_id, self.offering_id, self.name)
        _revision(self.revision)
        roles = {role.role_key: role for role in self.measurement_roles}
        if len(roles) != len(self.measurement_roles):
            raise UtilityConfigurationError('Duplicate measurement role')
        if not self.components or len({c.key for c in self.components}) != len(self.components):
            raise UtilityConfigurationError('Tariff requires unique components')
        used = set()
        for component in self.components:
            _required(component.key, component.title)
            if component.kind is ChargeKind.METERED:
                if component.channel_key not in roles:
                    raise UtilityConfigurationError('Missing tariff measurement role')
                role = roles[component.channel_key]
                if component.unit != role.unit:
                    raise UtilityConfigurationError('Incompatible component measurement unit')
                used.add(component.channel_key)
            elif component.kind in (ChargeKind.FIXED, ChargeKind.QUANTITY):
                if component.channel_key is not None:
                    raise UtilityConfigurationError('Non-metered component cannot bind a role')
                if component.kind is ChargeKind.QUANTITY:
                    _required(component.unit)
            else:
                raise UtilityConfigurationError('Unsupported calculation kind')
        if used != set(roles):
            raise UtilityConfigurationError('Unused tariff measurement role')


@dataclass(frozen=True)
class ServiceTariffPlan:
    """Provider-owned tariff independent of legacy offering classifications."""
    plan_id: str
    provider_id: str
    catalog_service_id: str
    name: str
    components: tuple[TariffComponentDefinition, ...]
    measurement_roles: tuple[TariffMeasurementRole, ...] = ()
    revision: int = 0

    def __post_init__(self):
        _required(self.catalog_service_id)
        # Reuse the structural validation of the compatibility DTO, then reject
        # quantity components which are permitted only in imported history.
        TariffPlan(self.plan_id, self.provider_id, self.name, self.components,
                   self.measurement_roles, self.revision)
        if any(component.kind is ChargeKind.QUANTITY for component in self.components):
            raise UtilityConfigurationError('Quantity configuration requires replacement')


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


def assert_provider_service_available(service: CatalogService, membership: ProviderService,
                                      provider: Provider) -> None:
    """Validate an active selection without affecting historic reads."""
    if (membership.provider_id != provider.supplier_id
            or membership.catalog_service_id != service.catalog_service_id):
        raise UtilityConfigurationError('Provider and service membership disagree')
    if provider.archived or service.archived or not membership.active:
        raise UtilityConfigurationError('Provider or service selection is inactive')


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


def assert_measurement_compatible(plan: HouseholdPlan | TariffPlan | ServiceTariffPlan, bindings: tuple[MeasurementBinding, ...],
                                  capabilities: tuple[MeterCapability, ...]) -> None:
    """Require every metered component exactly once and explicit available registers."""
    expected = {c.key: c for c in plan.components if c.kind is ChargeKind.METERED}
    if len(bindings) != len(expected) or {b.component_key for b in bindings} != set(expected):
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


def assert_offering_compatible(service_type: ServiceType, provider: Provider,
                               offering: ProviderOffering, plan: TariffPlan) -> None:
    if (offering.service_type_id != service_type.service_type_id
            or offering.provider_id != provider.supplier_id or plan.offering_id != offering.offering_id):
        raise UtilityConfigurationError('Provider, type and tariff ownership disagree')
    if service_type.archived or provider.archived or not offering.active:
        raise UtilityConfigurationError('Catalogue selection is inactive')
