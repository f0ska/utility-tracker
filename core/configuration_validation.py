"""Validation shared by household and service catalogue policy."""
from datetime import date


class HouseholdError(ValueError):
    """Invalid or incomplete household configuration."""


class UtilityConfigurationError(HouseholdError):
    """Invalid catalogue configuration or incompatible measurement sources."""


def _required(*values: str) -> None:
    if any(not value.strip() for value in values):
        raise UtilityConfigurationError('Identity, title and unit must be nonempty')


def validate_month(month: str) -> str:
    try:
        if len(month) != 7 or month[4] != '-' or not month[:4].isdigit() or not month[5:].isdigit():
            raise ValueError
        date(int(month[:4]), int(month[5:]), 1)
    except (ValueError, TypeError) as error:
        raise HouseholdError('Expected a valid calendar month YYYY-MM') from error
    return month
