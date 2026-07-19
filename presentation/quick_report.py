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
        zone_labels = {
            1: "Реквізити + показник:",
            2: "Реквізити + показники (Ніч/День):",
            3: "Реквізити + показники (Ніч/День/Пік):",
        }
        configured_channels = getattr(electricity, "active_channel_keys", ())
        zone_count = len(configured_channels or electricity.readings)
        has_complete_readings = len(electricity.readings) == zone_count
        if zone_count in zone_labels and has_complete_readings:
            text = " ".join(part for part in (
                electricity.account_number,
                *(_whole(reading.value) for reading in electricity.readings),
            ) if part)
            cards.append(QuickReportCard(electricity.title, (
                QuickReportItem(zone_labels[zone_count], text),
            )))
        elif electricity.readings:
            items = []
            if electricity.account_number:
                items.append(QuickReportItem(
                    "Особовий рахунок:", electricity.account_number
                ))
            items.extend(
                QuickReportItem(f"{reading.title}:", _whole(reading.value))
                for reading in electricity.readings
            )
            cards.append(QuickReportCard(electricity.title, tuple(items)))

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
        active_channels = getattr(utility, "active_channel_keys", ())
        if not active_channels and not utility.readings:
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
