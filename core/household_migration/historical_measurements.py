"""Resolve explicitly mapped historical measurement episodes."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from core.household_migration.encoding import parse_saved_decimal
from core.household_migration.records import (
    HistoricalImport,
    MigrationError,
    MigrationManifest,
    SavedMeteredLine,
    SourceInventory,
    StreamMapping,
)
from core.households import validate_month


def _historical_import(manifest: MigrationManifest, stream: StreamMapping, source: SourceInventory) -> HistoricalImport:
    """Resolve only explicit continuity evidence; never infer a physical episode."""
    option = stream.historical_episode
    if option is None:
        raise MigrationError('Explicit historical episode required')
    if manifest.version not in (2, 3) or stream.mode != 'new' or not stream.meter_present or stream.baseline_confirmed or stream.opening_values:
        raise MigrationError('Historical episode requires v2 or v3/new/present and no cutover openings or baseline confirmation')
    targets = dict(stream.channels)
    if not targets or set(targets) & set(source.real_episode_channels):
        raise MigrationError('Historical channels missing or have real episode authority')
    endpoints = tuple(sorted((e for e in source.endpoints if e.channel_id in targets), key=lambda e: (e.month, e.channel_id)))
    if not endpoints:
        raise MigrationError('Historical episode has no saved endpoints')
    if len({(e.channel_id, e.month) for e in endpoints}) != len(endpoints):
        raise MigrationError('Conflicting saved endpoints')
    earliest = min(e.month for e in endpoints)
    if option.opening_month >= manifest.cutover_month or option.opening_month > earliest:
        raise MigrationError('Historical opening must precede cutover and not follow earliest endpoint')
    first = {e.channel_id: e for e in endpoints if e.month == earliest}
    if option.baseline_kind != 'manual' and (option.opening_month != earliest or set(first) != set(targets)):
        raise MigrationError('Source-derived baseline requires complete earliest endpoint coverage')
    openings = dict(option.opening_values)
    evidence = []
    if option.baseline_kind == 'derived_saved_quantity':
        if openings:
            raise MigrationError('Derived baseline must not supply operator openings')
        channel_definitions = {c.channel_id: c for c in source.channels}
        service_channels = {s.service_key: set(s.channel_ids) for s in source.services}
        # Unknown saved metered identities in a participating service are ambiguous.
        for line in source.saved_lines:
            if line.month == earliest and line.charge_kind == 'metered' and service_channels.get(line.service_key, set()) & set(targets):
                if line.component_id is None or line.channel_id is None or line.catalog_kind != 'metered':
                    raise MigrationError(f'{line.source_pk}: unknown/contradictory metered component')
        for channel, target in targets.items():
            groups: dict[tuple[str, str], list[SavedMeteredLine]] = {}
            for line in source.saved_lines:
                if line.month == earliest and line.channel_id == channel:
                    if line.charge_kind != 'metered' or line.catalog_kind != 'metered' or line.unit != line.catalog_unit:
                        raise MigrationError(f'{line.source_pk}: incompatible saved component kind/unit')
                    definition = channel_definitions.get(channel)
                    if definition is None or (line.unit and line.unit != definition.unit):
                        raise MigrationError(f'{line.source_pk}: incompatible measurement unit')
                    groups.setdefault((line.service_key, line.component_key), []).append(line)
            if not groups:
                raise MigrationError(f'{channel}/{earliest}: missing saved metered quantity')
            candidates = []
            refs = [first[channel].source_pk]
            for (service, component), lines in sorted(groups.items()):
                refs.extend(line.source_pk for line in lines)
                if len(lines) == 1 and lines[0].interval_start is None and lines[0].interval_end is None:
                    quantity = parse_saved_decimal(lines[0].quantity)
                else:
                    expected = date.fromisoformat(earliest + '-01')
                    end = (expected.replace(day=28) + timedelta(days=4)).replace(day=1)
                    quantity = Decimal(0)
                    for line in sorted(lines, key=lambda row: row.interval_start or ''):
                        if line.interval_start is None or line.interval_end is None:
                            raise MigrationError(f'{line.source_pk}: mixed split/unsplit quantity')
                        start, last = date.fromisoformat(line.interval_start), date.fromisoformat(line.interval_end)
                        if start != expected or last < start or last >= end:
                            raise MigrationError(f'{line.source_pk}: overlapping/gapped saved intervals')
                        expected = last + timedelta(days=1)
                        quantity += parse_saved_decimal(line.quantity)
                    if expected != end:
                        raise MigrationError(f'{channel}/{earliest}: incomplete saved intervals')
                candidates.append((service + '/' + component, str(quantity)))
            quantities = {parse_saved_decimal(q) for _, q in candidates}
            if len(quantities) != 1:
                raise MigrationError(f'{channel}/{earliest}: conflicting component quantities')
            quantity = next(iter(quantities))
            endpoint = parse_saved_decimal(first[channel].value)
            if quantity == 0:
                prior_month = (date.fromisoformat(earliest + '-01') - timedelta(days=1)).strftime('%Y-%m')
                prior = [e for e in source.endpoints if e.channel_id == channel and e.month == prior_month]
                if len(prior) != 1 or parse_saved_decimal(prior[0].value) != endpoint:
                    raise MigrationError(f'{channel}/{earliest}: unsupported zero without prior endpoint evidence')
            opening = endpoint - quantity
            if opening < 0:
                raise MigrationError(f'{channel}/{earliest}: negative derived opening')
            openings[target] = str(opening)
            evidence.append((target, str(endpoint), str(quantity), tuple(candidates), tuple(refs)))
    elif set(openings) != set(targets.values()):
        raise MigrationError('Historical openings require complete channel coverage')
    if option.baseline_kind == 'earliest_saved':
        if any(parse_saved_decimal(openings[target]) != parse_saved_decimal(first[channel].value) for channel, target in targets.items()):
            raise MigrationError('Earliest baseline must equal saved endpoints')
    last_values = {channel: parse_saved_decimal(openings[target]) for channel, target in targets.items()}
    for endpoint in endpoints:
        validate_month(endpoint.month)
        number = parse_saved_decimal(endpoint.value)
        if endpoint.month >= manifest.cutover_month or number < last_values[endpoint.channel_id]:
            raise MigrationError(f'{endpoint.source_pk}: decreasing endpoint or endpoint after cutover')
        last_values[endpoint.channel_id] = number
    imported = tuple(e for e in endpoints if option.baseline_kind != 'earliest_saved' or e.month != earliest)
    return HistoricalImport(option.opening_month, tuple(sorted(openings.items())), imported, tuple(evidence))


def historical_import(manifest: MigrationManifest, stream: StreamMapping, source: SourceInventory) -> HistoricalImport:
    """Use enough precision for exact saved decimal additions and subtraction."""
    numbers = []
    for text in [e.value for e in source.endpoints] + [line.quantity for line in source.saved_lines]:
        try:
            number = Decimal(text) if isinstance(text, str) else Decimal('NaN')
        except InvalidOperation:
            continue
        if number.is_finite():
            numbers.append(number)
    highest = max((number.adjusted() for number in numbers), default=0)
    lowest = min((int(number.as_tuple().exponent) for number in numbers), default=0)
    with localcontext() as context:
        context.prec = max(28, highest - lowest + len(str(len(numbers))) + 10)
        resolved = _historical_import(manifest, stream, source)
        from core.metering import (
            ChannelValue,
            MeasurementChannel,
            MeasurementStream,
            MeterBoundary,
            MeterEpisode,
            MonthlyReading,
            calculate_monthly_consumption,
        )
        channels = {c.channel_id: c for c in source.channels}
        physical = MeasurementStream(stream.stream_id, stream.household_id, tuple(MeasurementChannel(target, channels[legacy].role, channels[legacy].unit) for legacy, target in stream.channels))
        grouped: dict[str, list[ChannelValue]] = {}
        targets = dict(stream.channels)
        for endpoint in resolved.endpoints:
            grouped.setdefault(endpoint.month, []).append(ChannelValue(targets[endpoint.channel_id], Decimal(endpoint.value)))
        episode = MeterEpisode('validated-import', stream.stream_id, MeterBoundary(resolved.opening_month, 0), tuple(ChannelValue(k, Decimal(v)) for k, v in resolved.openings), readings=tuple(MonthlyReading(month, tuple(values)) for month, values in sorted(grouped.items())))
        calculate_monthly_consumption(physical, (episode,), manifest.cutover_month)
        return resolved
