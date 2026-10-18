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

    def reading_account(utility):
        reading_key = getattr(utility, "reading_account_key", "")
        payment_key = getattr(utility, "account_key", "")
        reading_number = getattr(utility, "reading_account_number", "")
        if reading_key and reading_key != payment_key:
            return reading_number
        return reading_number or utility.account_number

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
                reading_account(electricity),
                *(_whole(reading.value) for reading in electricity.readings),
            ) if part)
            cards.append(QuickReportCard(electricity.title, (
                QuickReportItem(zone_labels[zone_count], text),
            )))
        elif electricity.readings:
            items = []
            if reading_account(electricity):
                items.append(QuickReportItem(
                    "Особовий рахунок:", reading_account(electricity)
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
        if getattr(utility, 'episode_provenance', None) is not None and not utility.readings:
            continue
        items = []
        if reading_account(utility):
            items.append(QuickReportItem(account_label, reading_account(utility)))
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
        if reading_account(utility):
            items.append(QuickReportItem(
                "Особовий рахунок:", reading_account(utility)
            ))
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
