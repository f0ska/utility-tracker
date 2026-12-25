"""Captions and cell rules of period details shared by both desktops."""

SUMMARY_TAB = "Зведена"
SUMMARY_TITLE = "Зведена таблиця рахунків"
SETTLEMENTS_TITLE = "Оплати та баланс"


def is_numeric(value: str) -> bool:
    """Whether a cell holds an amount or a number and aligns to the right."""
    text = value.strip()
    return any(character.isdigit() for character in text) and (
        "грн" in text or text.replace(".", "").replace(",", "").isdigit()
    )
