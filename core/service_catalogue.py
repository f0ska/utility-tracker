"""Shared providers, selectable services and tariff configuration."""
from dataclasses import dataclass
from typing import Literal

from core.catalog import ChargeKind, TariffComponentDefinition
from core.configuration_validation import (
    UtilityConfigurationError,
    _required,
    validate_month,
)
from core.metering_records import Supplier

Provider = Supplier
MeasurementKind = Literal['energy', 'volume', 'count', 'none']


def _revision(value: int) -> None:
    if value < 0:
        raise UtilityConfigurationError('Revision must be nonnegative')


@dataclass(frozen=True)
class CatalogService:
    """A globally selectable catalogue service referenced by provider services and service tariff plans."""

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
    """A service classification by measurement kind used by offerings and optional meter metadata."""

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


def zone_role(group: str, number: int) -> str:
    if not group.strip() or group != group.strip() or ':' in group or type(number) is not int or number < 1:
        raise UtilityConfigurationError('Вкажіть групу та додатний номер зони.')
    return f'{group}:{number}'


def parse_zone_role(role: str) -> tuple[str, int]:
    group, separator, number = role.partition(':')
    if not separator or not number.isascii() or not number.isdecimal() or number.startswith('0'):
        raise UtilityConfigurationError('Вкажіть групу та додатний номер зони.')
    ordinal = int(number)
    if zone_role(group, ordinal) != role:
        raise UtilityConfigurationError('Некоректний номер зони.')
    return group, ordinal


def validate_tariff_zones(roles: tuple[TariffMeasurementRole, ...]) -> None:
    groups: dict[str, set[int]] = {}
    for role in roles:
        group, number = parse_zone_role(role.role_key)
        groups.setdefault(group, set()).add(number)
    if any(numbers != set(range(1, len(numbers) + 1)) for numbers in groups.values()):
        raise UtilityConfigurationError('Номери зон у групі мають бути послідовними від 1.')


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


def assert_provider_service_available(service: CatalogService, membership: ProviderService,
                                      provider: Provider) -> None:
    """Validate an active selection without affecting historic reads."""
    if (membership.provider_id != provider.supplier_id
            or membership.catalog_service_id != service.catalog_service_id):
        raise UtilityConfigurationError('Provider and service membership disagree')
    if provider.archived or service.archived or not membership.active:
        raise UtilityConfigurationError('Provider or service selection is inactive')


def assert_offering_compatible(service_type: ServiceType, provider: Provider,
                               offering: ProviderOffering, plan: TariffPlan) -> None:
    if (offering.service_type_id != service_type.service_type_id
            or offering.provider_id != provider.supplier_id or plan.offering_id != offering.offering_id):
        raise UtilityConfigurationError('Provider, type and tariff ownership disagree')
    if service_type.archived or provider.archived or not offering.active:
        raise UtilityConfigurationError('Catalogue selection is inactive')
