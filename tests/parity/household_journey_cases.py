"""Invented data and expected results of the household journeys both desktops run through their own controls."""
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from sqlite3 import connect
from typing import Any
from unittest import TestCase

from application.catalogue_storage import CatalogServiceCommand
from application.household_storage import MeterInstallation, ServiceSetup
from core.catalog import ChargeKind, TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdContext, MeasurementBinding, MeterCapability
from core.service_catalogue import (
    CatalogService,
    ServiceTariffPlan,
    TariffMeasurementRole,
)

# From an empty database to the first payment.

BILLED_MONTH = '2026-02'
HEATING_AMOUNT = '410.75'

# Service, provider, tariff, billing method and the unit and price of each tariff component.
CATALOGUE = (
    ('Вода', 'Водоканал', 'Вода за водомірами', 'metered', (
        ('Холодна вода', 'м³', '12.50'), ('Гаряча вода', 'м³', '35.00'),
    )),
    ('Електрика', 'Енергопостачальник', 'Три зони', 'metered', (
        ('Пік', 'МВт·год', '6.48'), ('День', 'МВт·год', '4.32'), ('Ніч', 'МВт·год', '2.16'),
    )),
    ('Інтернет', 'Інтернет-провайдер', 'Домашній інтернет', 'fixed', (
        ('Абонплата', '', '250.00'),
    )),
    ('Опалення', 'Теплопостачальник', None, 'monthly_amount', ()),
)
ELECTRICITY_ZONES = {'День': '1', 'Ніч': '2', 'Пік': '3'}

# Meter, unit and the opening and first reading of each zone.
METERS = (
    ('Холодний водомір', 'м³', (('Холодна вода', '100', '103'),)),
    ('Гарячий водомір', 'м³', (('Гаряча вода', '200', '202'),)),
    ('Тризонний лічильник', 'МВт·год', (('День', '300', '310'), ('Ніч', '400', '404'), ('Пік', '500', '503'))),
)

AMOUNTS_DUE = {
    'Вода': Decimal('107.50'),
    'Електрика': Decimal('71.28'),
    'Інтернет': Decimal('250.00'),
    'Опалення': Decimal('410.75'),
}


def account_title(service: str) -> str:
    return f'Рахунок · {service}'


def reading_sources(installations: Iterable[MeterInstallation]) -> dict[str, tuple[str, str]]:
    """The stream and channel of each zone of METERS."""
    streams = {item.metadata.name: item.snapshot.stream for item in installations}
    return {
        zone: (streams[name].stream_id, channel.channel_id)
        for name, _unit, zones in METERS
        for (zone, _opening, _reading), channel in zip(zones, streams[name].channels, strict=True)
    }


def assert_first_charges(
    test: TestCase, database: Path, household_id: str, sources: Mapping[str, tuple[str, str]],
) -> None:
    """The stored first month: its readings, charges and charge lines."""
    with closing(connect(database)) as reopened:
        test.assertEqual({sources[zone]: Decimal(reading) for _, _, zones in METERS for zone, _, reading in zones},
                         {(stream, channel): Decimal(value) for stream, channel, value in reopened.execute(
                             "SELECT stream_id,channel_id,value FROM metering_episode_values WHERE month=? AND kind='monthly'",
                             (BILLED_MONTH,),
                         )})
        test.assertEqual({
            'Вода': ('metered', Decimal('107.50'), None),
            'Електрика': ('metered', Decimal('71.28'), None),
            'Інтернет': ('fixed', Decimal('250.00'), None),
            'Опалення': ('monthly_amount', None, Decimal('410.75')),
        }, {
            title: (method, Decimal(calculated) if calculated is not None else None,
                    Decimal(billed) if billed is not None else None)
            for title, method, calculated, billed in reopened.execute(
                'SELECT title,billing_method,calculated,billed FROM household_charges WHERE household_id=? AND month=?',
                (household_id, BILLED_MONTH),
            )
        })
        test.assertEqual({
            'Холодна вода': (Decimal('3'), Decimal('37.50')),
            'Гаряча вода': (Decimal('2'), Decimal('70.00')),
            'День': (Decimal('10'), Decimal('43.20')),
            'Ніч': (Decimal('4'), Decimal('8.64')),
            'Пік': (Decimal('3'), Decimal('19.44')),
            'Абонплата': (None, Decimal('250.00')),
        }, {title: (Decimal(quantity) if quantity is not None else None, Decimal(amount))
            for title, quantity, amount in reopened.execute(
                'SELECT title,quantity,amount FROM household_charge_lines WHERE household_id=? AND month=?',
                (household_id, BILLED_MONTH),
            )})


def assert_first_payments(
    test: TestCase, database: Path, household_id: str, accounts: Mapping[str, str], paid_on: str,
) -> None:
    """One stored payment of the whole amount for each service, on the account of that service."""
    with closing(connect(database)) as reopened:
        payments = reopened.execute('''SELECT h.title,p.account_id,p.amount,p.source_month,p.paid_date
            FROM household_payments p JOIN household_charges h
              ON h.household_id=p.household_id AND h.month=p.source_month AND h.service_id=p.source_service_id
            WHERE p.household_id=?''', (household_id,)).fetchall()
    test.assertCountEqual(
        [(title, accounts[account_title(title)], amount, BILLED_MONTH, paid_on) for title, amount in AMOUNTS_DUE.items()],
        [(title, account, Decimal(amount), source, paid) for title, account, amount, source, paid in payments],
    )


# A dated change of the provider.

# Readings of the shared meter: at the start, at the transfer, at the end of February and at the second transfer.
OPENING, TRANSFER_READING, FEBRUARY_READING, FINAL_READING = '100', '150', '180', '210'
# What each connection used, in cubic metres.
RETIRING_USE, SUCCESSOR_USE, SHARED_USE, FINAL_USE = Decimal(50), Decimal(30), Decimal(80), Decimal(30)

OLD_PROVIDER, NEW_PROVIDER = 'Старий постачальник', 'Новий постачальник'
SWITCHED_CATALOGUE_SERVICE = 'Облік води'
SWITCHED_METER = 'Водомір передачі'
SWITCHED_SERVICE, SHARING_SERVICE = 'Питна вода', 'Спільний споживач'


@dataclass(frozen=True)
class ProviderSwitch:
    """Two providers of one metered service, each with a tariff and an account of the household."""

    old: str
    new: str
    accounts: Mapping[str, str]


def create_provider_switch(workflow: Any, context: HouseholdContext) -> ProviderSwitch:
    """Offer SWITCHED_CATALOGUE_SERVICE for 2 a cubic metre from both providers; name tariffs and accounts old and new."""
    old, new = (workflow.create_provider(name).supplier_id for name in (OLD_PROVIDER, NEW_PROVIDER))
    workflow.save_catalog_service_with_providers(
        CatalogServiceCommand(CatalogService('dated-water', SWITCHED_CATALOGUE_SERVICE)), (old, new), (),
    )
    accounts = {}
    for provider, key in ((old, 'old'), (new, 'new')):
        workflow.create_service_tariff_plan(ServiceTariffPlan(
            key, provider, 'dated-water', key,
            (TariffComponentDefinition('volume', 'Обсяг', ChargeKind.METERED, 'м³', '1:1',
                                       (TariffRateDefinition('2026-01-01', Decimal('2')),)),),
            (TariffMeasurementRole('1:1', 'Обсяг', 'м³'),),
        ))
        personal = workflow.create_supplier_account(context, provider, key)
        accounts[provider] = workflow.create_account(context, key, personal.supplier_account_id).account_id
    return ProviderSwitch(old, new, accounts)


def connect_to_old_provider(workflow: Any, context: HouseholdContext, switch: ProviderSwitch, title: str) -> str:
    """Connect one more consumer of SWITCHED_METER from February 2026 and return its service."""
    assert context.household_id is not None
    stream_id = next(item.snapshot.stream.stream_id for item in workflow.meter_installations(context)
                     if item.metadata.name == SWITCHED_METER)
    return workflow.commit_service(workflow.prepare_service(ServiceSetup(
        context.household_id, switch.old, switch.accounts[switch.old], 'metered', '2026-02', 'dated-water', title, 'old',
        bindings=(MeasurementBinding('new', 'volume', '1:1', '2026-02', (MeterCapability(stream_id, '1', 'м³'),)),),
    ))).service_id
