"""Number formatting shared by both desktops."""
from decimal import Decimal


def format_decimal(value: Decimal) -> str:
    """Format a decimal without rounding or insignificant trailing zeroes."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text
