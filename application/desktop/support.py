from collections import Counter
from collections.abc import Hashable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from application.desktop.contract import FieldProblem, ValidationError


def distinct_labels[KeyT: Hashable](items: list[tuple[KeyT, str]]) -> dict[KeyT, str]:
    """Number equal visible names, leaving out numbers a real name already shows."""
    totals = Counter(name for _, name in items)
    taken = set(totals)
    last: Counter[str] = Counter()
    result = {}
    for key, name in items:
        label = name
        while totals[name] > 1 and label in taken:
            last[name] += 1
            label = f'{name} №{last[name]}'
        taken.add(label)
        result[key] = label
    return result


def previous_period(now):
    if isinstance(now, datetime) and now.tzinfo is not None:
        now = now.astimezone(ZoneInfo('Europe/Kyiv'))
    return (now.replace(day=1) - timedelta(days=1)).isoformat()[:7]


def payment_due_date(period):
    year, month = map(int, period.split("-"))
    due_month = month + 1
    due_year = year
    if due_month == 13:
        due_year += 1
        due_month = 1
    return date(due_year, due_month, 20)


def parse_decimal(raw, field_key, label):
    """Read an optional non-negative number; the message names the field as its form does."""
    text = raw.strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise ValidationError(
            f"Некоректне числове значення: {label}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        ) from error
    if not value.is_finite() or value < 0:
        raise ValidationError(
            f"Некоректне числове значення: {label}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        )
    return value
