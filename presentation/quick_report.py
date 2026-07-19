from dataclasses import dataclass


@dataclass(frozen=True)
class QuickReportItem:
    label: str
    text: str


@dataclass(frozen=True)
class QuickReportCard:
    title: str
    items: tuple[QuickReportItem, ...]


def build_quick_report(details):
    """Project per-provider clipboard actions without inventing one format."""
    cards = []
    by_key = {utility.service_key: utility for utility in details.utilities}

    electricity = by_key.get("electricity")
    if electricity:
        readings = {item.channel_key: item for item in electricity.readings}
        night = readings.get("night")
        day = readings.get("day")
        if night and day:
            text = " ".join(part for part in (
                electricity.account_number,
                _whole(night.value),
                _whole(day.value),
            ) if part)
            cards.append(QuickReportCard(electricity.title, (
                QuickReportItem(
                    "Реквізити + показники (Ніч/День):", text
                ),
            )))

    for service_key, card_title, account_label, reading_label in (
        ("gas", "Газ", "Особовий рахунок розподілу:",
         "Показник лічильника споживання:"),
        ("water", "Водоканал", "Особовий рахунок:",
         "Показник лічильника:"),
    ):
        utility = by_key.get(service_key)
        if not utility:
            continue
        items = []
        if utility.account_number:
            items.append(QuickReportItem(account_label, utility.account_number))
        for reading in utility.readings:
            items.append(QuickReportItem(reading_label, _whole(reading.value)))
        if items:
            cards.append(QuickReportCard(card_title, tuple(items)))

    handled = {"electricity", "gas", "gas_dist", "water"}
    for utility in details.utilities:
        if utility.service_key in handled:
            continue
        items = []
        if utility.account_number:
            items.append(QuickReportItem("Особовий рахунок:", utility.account_number))
        items.extend(
            QuickReportItem(f"{reading.title}:", _decimal(reading.value))
            for reading in utility.readings
        )
        if items:
            cards.append(QuickReportCard(utility.title, tuple(items)))

    return tuple(cards)


def _whole(value):
    return format(value, ".0f")


def _decimal(value):
    return format(value, "f")
