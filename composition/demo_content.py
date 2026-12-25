"""Fictional household history written through the desktop workflows."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from adapters.onboarding_sqlite import SQLiteCatalogueInitialConfiguration
from application.catalogue_storage import CatalogServiceCommand
from application.desktop.interfaces import DesktopWorkflows
from application.desktop.support import previous_period
from application.household_storage import MeterMetadata, ServiceSetup
from composition import build_desktop_application
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import MeasurementBinding, MeterCapability, next_month
from core.payments import PaymentAmountChoice
from core.service_catalogue import (
    CatalogService,
    ServiceTariffPlan,
    TariffMeasurementRole,
)

_MONTHS = 6
_TARIFF_CHANGE_MONTH = 3
_CORRECTED_BILL_MONTH = 2


@dataclass(frozen=True)
class _Charge:
    title: str
    rate: str
    zone: int | None = None
    changed_rate: str | None = None


@dataclass(frozen=True)
class _Service:
    key: str
    title: str
    provider: str
    charges: tuple[_Charge, ...]
    unit: str = ""
    zones: tuple[str, ...] = ()
    openings: tuple[int, ...] = ()
    usage: tuple[tuple[int, ...], ...] = ()


_SERVICES = (
    _Service(
        "electricity", "Електроенергія", "Демо Світло",
        (_Charge("Денна зона", "5.00", 1), _Charge("Нічна зона", "2.50", 2)),
        "кВт·год", ("День", "Ніч"), (1000, 500),
        ((110, 60), (95, 55), (120, 70), (105, 50), (130, 75), (140, 80)),
    ),
    _Service(
        "water", "Водопостачання", "Демо Вода",
        (_Charge("Постачання", "20.00", 1, "24.00"), _Charge("Відведення", "15.00", 1, "18.00")),
        "м³", ("Вода",), (100,), ((7,), (8,), (6,), (9,), (7,), (8,)),
    ),
    _Service(
        "gas", "Газ", "Демо Газ", (_Charge("Газ", "10.00", 1),),
        "м³", ("Газ",), (300,), ((12,), (10,), (15,), (28,), (45,), (60,)),
    ),
    _Service("waste", "Вивезення відходів", "Демо Довкілля", (_Charge("Щомісячна плата", "100.00"),)),
)


def _reported_months(now: datetime) -> tuple[str, ...]:
    month = f"{now.year:04}-{now.month:02}"
    months = []
    for _ in range(_MONTHS):
        month = previous_period(datetime.strptime(month, "%Y-%m"))
        months.append(month)
    return tuple(reversed(months))


class _DemoHistory:
    """Repeat what a user does each month under the clock of that month."""

    def __init__(self, database: Path, now: datetime):
        self._months = _reported_months(now)
        self._now = now
        self._set_day(self._months[0], 1)
        SQLiteCatalogueInitialConfiguration(database, now=self._now).complete()
        self._workflows: DesktopWorkflows = build_desktop_application(
            database=database, clock=lambda: self._now,
        ).workflows
        self._service_keys: dict[str, _Service] = {}

    def _set_day(self, month: str, day: int) -> None:
        year, number = map(int, month.split("-"))
        self._now = self._now.replace(
            year=year, month=number, day=day, hour=0, minute=0, second=0, microsecond=0,
        )

    def write(self) -> None:
        workflows = self._workflows
        household = workflows.create_household(
            workflows.enter_household_management(), "Демо-оселя", "м. Вигадане, вул. Прикладна, 1",
        )
        workflows.select_household(household.household_id)
        for number, service in enumerate(_SERVICES, 1):
            self._connect(household.household_id, service, f"DEMO-{number:04}")
        for index, month in enumerate(self._months):
            self._set_day(next_month(month), 1)
            self._submit_readings(index, month)
            self._submit_bills(index, month)
            if index < _MONTHS - 1:  # The last month waits for payment.
                self._set_day(next_month(month), 12)
                self._pay(month)

    def _connect(self, household_id: str, service: _Service, account_number: str) -> None:
        workflows = self._workflows
        context = workflows.context
        assert context is not None
        start = self._months[0]
        provider = workflows.create_provider(service.provider).supplier_id
        workflows.save_catalog_service_with_providers(
            CatalogServiceCommand(CatalogService(service.key, service.title)), (provider,), (),
        )
        components = tuple(self._component(number, charge, service) for number, charge in enumerate(service.charges, 1))
        roles = tuple(
            TariffMeasurementRole(f"main:{number}", zone, service.unit)
            for number, zone in enumerate(service.zones, 1)
        )
        plan = ServiceTariffPlan(
            f"demo-{service.key}", provider, service.key, f"Демо-тариф: {service.title}", components, roles,
        )
        workflows.create_service_tariff_plan(plan)
        bindings: tuple[MeasurementBinding, ...] = ()
        if service.zones:
            meter = workflows.add_meter_installation(
                context, start, service.key, len(service.zones),
                MeterMetadata(
                    f"Лічильник: {service.title}", f"{account_number}-M",
                    service.zones if len(service.zones) > 1 else (), None,
                ),
                tuple(Decimal(value) for value in service.openings),
            )
            stream = meter.snapshot.stream
            bindings = tuple(
                MeasurementBinding("new", component.key, component.channel_key, start, (
                    MeterCapability(
                        stream.stream_id, component.channel_key.partition(":")[2], component.unit,
                    ),
                ))
                for component in components if component.channel_key is not None
            )
        supplier_account = workflows.create_supplier_account(context, provider, account_number)
        account = workflows.create_account(context, service.title, supplier_account.supplier_account_id)
        connected = workflows.commit_service(workflows.prepare_service(ServiceSetup(
            household_id, provider, account.account_id, "metered" if service.zones else "fixed",
            start, service.key, plan_id=plan.plan_id, bindings=bindings,
            submission_supplier_account_id=supplier_account.supplier_account_id if service.zones else None,
        )))
        self._service_keys[connected.service_id] = service

    def _component(self, number: int, charge: _Charge, service: _Service) -> TariffComponentDefinition:
        rates = [TariffRateDefinition(f"{self._months[0]}-01", Decimal(charge.rate))]
        if charge.changed_rate is not None:
            rates.append(TariffRateDefinition(
                f"{self._months[_TARIFF_CHANGE_MONTH]}-16", Decimal(charge.changed_rate),
            ))
        metered = charge.zone is not None
        return TariffComponentDefinition(
            f"charge-{number}", charge.title, ChargeKind.METERED if metered else ChargeKind.FIXED,
            service.unit if metered else "", f"main:{charge.zone}" if metered else None, tuple(rates),
        )

    def _submit_readings(self, index: int, month: str) -> None:
        form = self._workflows.period_form(month)
        values = {}
        for group in form.groups:
            service = self._service_keys[group.service_key]
            for zone, field in enumerate(group.fields):
                used = sum(usage[zone] for usage in service.usage[:index + 1])
                values[field.key] = str(service.openings[zone] + used)
        self._workflows.submit_period(form.submission(values))

    def _submit_bills(self, index: int, month: str) -> None:
        for service_id, service in self._service_keys.items():
            payment = self._workflows.payment_form(month, service_id)
            amount = next(
                option.amount for option in payment.options if option.choice is PaymentAmountChoice.CALCULATED
            )
            assert amount is not None
            if index == _CORRECTED_BILL_MONTH and service.key == "gas":
                amount += Decimal("7.50")
            form = self._workflows.billed_form(month, service_id)
            self._workflows.submit_billed(form.submission(str(amount)))

    def _pay(self, month: str) -> None:
        for service_id in self._service_keys:
            form = self._workflows.payment_form(month, service_id)
            self._workflows.submit_payment(form.submission(PaymentAmountChoice.BILLED))


def write_demo_database(database: Path, now: datetime) -> None:
    """Create a database whose reported months end just before the month of now."""
    _DemoHistory(database, now).write()
