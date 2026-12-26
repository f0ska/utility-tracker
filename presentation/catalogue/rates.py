"""Dated prices of tariffs as the catalogue reads and shows them."""
from datetime import date
from decimal import Decimal, InvalidOperation

from core.catalog import TariffComponentDefinition, TariffRateDefinition
from core.households import HouseholdPlan
from presentation.household_display import (
    distinct_labels,
    tariff_components_with_currency,
)

UNSET = 'не задано'
INVALID_PRICE = 'Вкажіть невід’ємну числову ціну.'
INVALID_DATE = 'Вкажіть дату у форматі РРРР-ММ-ДД.'


def parse_date(text: str) -> date:
    try:
        result = date.fromisoformat(text)
        if result.isoformat() == text:
            return result
    except ValueError:
        pass
    raise ValueError(INVALID_DATE)


def parse_price(text: str) -> Decimal | None:
    """Read a price; an empty field leaves it unset."""
    entered = text.strip()
    if not entered:
        return None
    try:
        value = Decimal(entered.replace(',', '.'))
        if value.is_finite() and value >= 0:
            return value
    except InvalidOperation:
        pass
    raise ValueError(INVALID_PRICE)


def rate_at(component: TariffComponentDefinition, day: date) -> TariffRateDefinition | None:
    applicable = [rate for rate in component.rates if rate.effective_from <= day.isoformat()]
    return max(applicable, key=lambda rate: rate.effective_from, default=None)


def price_text(value: Decimal | None) -> str:
    return '' if value is None else format(value, 'f')


def currency(component: TariffComponentDefinition) -> str:
    return f'грн/{component.unit or "місяць"}'


def rate_text(component: TariffComponentDefinition, rate: TariffRateDefinition | None) -> str:
    if rate is None or rate.value is None:
        return UNSET
    return f'{price_text(rate.value)} {currency(component)}'


def shared_rate_rows(plan: HouseholdPlan) -> list[tuple[str, str, str, str]]:
    """Every dated rate of a shared plan: component, date, rate and unit."""
    titles = distinct_labels([(component.key, component.title) for component in plan.components])
    rows = []
    for component, unit in tariff_components_with_currency(plan):
        title = titles[component.key]
        rows.extend((title, rate.effective_from, UNSET if rate.value is None else str(rate.value), unit)
                    for rate in component.rates)
        if not component.rates:
            rows.append((title, '—', UNSET, unit))
    return rows
