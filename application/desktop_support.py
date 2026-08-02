from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from application.desktop_contract import FieldProblem, ValidationError


def previous_period(now):
    return (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def payment_due_date(period):
    year, month = map(int, period.split("-"))
    due_month = month + 1
    due_year = year
    if due_month == 13:
        due_year += 1
        due_month = 1
    return date(due_year, due_month, 20)


def parse_decimal(raw, field_key):
    text = raw.strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as error:
        raise ValidationError(
            f"Некоректне числове значення: {field_key}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        ) from error
    if not value.is_finite() or value < 0:
        raise ValidationError(
            f"Некоректне числове значення: {field_key}",
            (FieldProblem(field_key, "Введіть невід'ємне число"),),
        )
    return value
