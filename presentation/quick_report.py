from application.desktop.contract import QuickReportCard, QuickReportItem


def build_quick_report(details) -> tuple[QuickReportCard, ...]:
    """Project per-provider clipboard actions without inventing one format."""
    cards = []

    def reading_account(utility):
        reading_number = getattr(utility, 'reading_account_number', '')
        context = getattr(utility, 'quick_report_context', None)
        explicit = context.submission_account_explicit if context is not None else getattr(utility, 'submission_account_explicit', False)
        if explicit:
            return reading_number
        reading_key = getattr(utility, 'reading_account_key', '')
        account_key = context.account_key if context is not None else getattr(utility, 'account_key', '')
        if reading_key and reading_key != account_key:
            return reading_number
        return reading_number or utility.account_number

    # Iterate instances; preset classification must never collapse duplicates.
    for utility in details.utilities:
        context = getattr(utility, 'quick_report_context', None)
        preset_key = context.preset_key if context is not None else getattr(utility, 'preset_key', '')
        service_key = context.service_key if context is not None else utility.service_key
        explicit = context.submission_account_explicit if context is not None else getattr(utility, 'submission_account_explicit', False)
        catalogue = getattr(utility, 'catalogue_reading_captions', False)
        kind = '' if catalogue else preset_key or service_key
        account = reading_account(utility)
        if kind == 'electricity':
            zone_labels = {1: 'Реквізити + показник:', 2: 'Реквізити + показники (Ніч/День):', 3: 'Реквізити + показники (Ніч/День/Пік):'}
            zone_count = len(getattr(utility, 'active_channel_keys', ()) or utility.readings)
            if zone_count in zone_labels and len(utility.readings) == zone_count:
                text = ' '.join(p for p in (account, *(_whole(r.value) for r in utility.readings)) if p)
                cards.append(QuickReportCard(utility.title, (QuickReportItem(zone_labels[zone_count], text),)))
                continue
        if kind == 'gas_dist':
            continue
        if not utility.readings and (explicit or getattr(utility, 'episode_provenance', None) is not None):
            continue
        if kind not in ('gas', 'water', 'electricity') and not (getattr(utility, 'active_channel_keys', ()) or utility.readings):
            continue
        items = []
        label = 'Особовий рахунок розподілу:' if kind == 'gas' else 'Особовий рахунок:'
        if account:
            items.append(QuickReportItem(label, account))
        for reading in utility.readings:
            label = ('Показник лічильника споживання:' if kind == 'gas' else 'Показник лічильника:') if kind in ('gas', 'water') else f'{reading.title}:'
            if catalogue and reading.unit:
                label = f'{reading.title} ({reading.unit}):'
            items.append(QuickReportItem(label, _whole(reading.value) if kind in ('electricity', 'gas', 'water') else _decimal(reading.value)))
        if items:
            title = utility.title or '' if preset_key else {'gas': 'Газ', 'water': 'Водоканал'}.get(kind, utility.title or '')
            cards.append(QuickReportCard(title, tuple(items)))
    return tuple(cards)


def _whole(value):
    return format(value, ".0f")


def _decimal(value):
    return format(value, "f")
