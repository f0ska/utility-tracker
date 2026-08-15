import re
from datetime import date


def normalize_effective_date(value: str) -> str:
    """Return the canonical tariff date; old month keys mean their first day."""
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value or ""):
        return value + "-01"
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", value or ""):
        raise ValueError("Tariff effective date must use YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Tariff effective date must use YYYY-MM-DD") from error
    return value
