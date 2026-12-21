"""Validated frozen legacy projections and correction inputs for imported bills."""
import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from enum import Enum
from typing import Literal, overload

from adapters.metering_provenance import decode_episode, encode_episode
from application.household_storage import HouseholdBillDetails, QuickReportContext
from core.catalog import (
    ChargeKind,
    MeterChannelDefinition,
    TariffComponentDefinition,
    UtilityDefinition,
)
from core.households import HouseholdError
from core.period_workflow import (
    CalculationDetailsStatus,
    MeterReadingSnapshot,
    NamedValue,
    UtilityPeriodInput,
    calculate_utility_period,
)
from core.services import BillingMode

SOURCE_KIND = 'legacy_import'


def _keys(value, names):
    if not isinstance(value, dict) or set(value) != set(names.split()):
        raise ValueError('Invalid imported provenance fields')
    return value


@overload
def _number(value, nullable: Literal[False] = False) -> Decimal: ...


@overload
def _number(value, nullable: Literal[True]) -> Decimal | None: ...


def _number(value, nullable=False):
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise ValueError('Decimal text required')
    result = Decimal(value)
    if not result.is_finite() or result < 0:
        raise ValueError('Invalid imported quantity')
    return result


def _default(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    raise TypeError(type(value).__name__)


def encode_imported_history(details, definition, period_input, *, previous_readings=(), metered_quantities=None, raw_source, calculated_eligible):
    """Capture original public details plus original calculation inputs, before translation.

    Component/channel keys in definition and inputs must already be translated to
    target plan keys; raw_source retains the complete original references/payload.
    """
    payload = {
        'source_kind': SOURCE_KIND, 'version': 1,
        'detail': {'billing_mode': details.billing_mode.value, 'calculation_details': details.calculation_details.value,
                   'readings': [asdict(r) for r in details.readings], 'active_channel_keys': list(details.active_channel_keys),
                   'reading_account_key': details.reading_account_key,
                   'quick_report_context': asdict(QuickReportContext(details.service_key, getattr(details, 'preset_key', ''), details.account_key, getattr(details, 'submission_account_explicit', False))),
                   'episode': None if details.episode_provenance is None else encode_episode(details.episode_provenance, details.period)},
        'correction': {'billing_mode': definition.billing_mode.value,
                       'channels': [asdict(c) for c in definition.channels], 'components': [asdict(c) for c in definition.components],
                       'readings': [asdict(v) for v in period_input.readings], 'previous_readings': [asdict(v) for v in previous_readings],
                       'quantities': [asdict(v) for v in period_input.quantities],
                       'metered_quantities': None if metered_quantities is None else [asdict(v) for v in metered_quantities]},
        'raw_source': raw_source, 'calculated_eligible': calculated_eligible, 'corrections': [],
    }
    raw = json.dumps(payload, default=_default, sort_keys=True, separators=(',', ':'))
    decode_imported_history(raw, details.period)
    return raw


def decode_imported_history(raw, month):
    try:
        data = json.loads(raw)
        fields = 'source_kind version detail correction raw_source calculated_eligible corrections'
        if isinstance(data, dict) and data.get('version') == 2:
            fields += ' reading_amendments'
        _keys(data, fields)
        if data['source_kind'] != SOURCE_KIND or type(data['version']) is not int or data['version'] not in (1, 2) or type(data['calculated_eligible']) is not bool:
            raise ValueError('Unsupported imported provenance')
        detail = _keys(data['detail'], 'billing_mode calculation_details readings active_channel_keys reading_account_key episode quick_report_context')
        report = _keys(detail['quick_report_context'], 'service_key preset_key account_key submission_account_explicit')
        if any(not isinstance(report[k], str) for k in ('service_key', 'preset_key', 'account_key')) or type(report['submission_account_explicit']) is not bool:
            raise ValueError('Invalid quick-report context')
        BillingMode(detail['billing_mode'])
        CalculationDetailsStatus(detail['calculation_details'])
        if not isinstance(detail['active_channel_keys'], list) or any(not isinstance(k, str) for k in detail['active_channel_keys']) or not isinstance(detail['reading_account_key'], str):
            raise ValueError('Invalid imported detail')
        for reading in detail['readings']:
            _keys(reading, 'channel_key title unit value previous')
            if any(not isinstance(reading[k], str) for k in ('channel_key', 'title', 'unit')):
                raise ValueError('Invalid imported reading')
            _number(reading['value'])
            _number(reading['previous'], True)
        if data['version'] == 2:
            amendments = data['reading_amendments']
            if not isinstance(amendments, dict) or not amendments:
                raise ValueError('Invalid reading amendments')
            readings = {reading['channel_key']: reading['value'] for reading in detail['readings']}
            for channel, value in amendments.items():
                if channel not in readings or _number(value) != _number(readings[channel]):
                    raise ValueError('Invalid amended reading')
        if detail['episode'] is not None:
            decode_episode(detail['episode'], month)
        correction = _keys(data['correction'], 'billing_mode channels components readings previous_readings quantities metered_quantities')
        BillingMode(correction['billing_mode'])
        for channel in correction['channels']:
            _keys(channel, 'key title unit show_unit')
            if any(not isinstance(channel[k], str) for k in ('key', 'title', 'unit')) or type(channel['show_unit']) is not bool:
                raise ValueError('Invalid imported channel')
        for component in correction['components']:
            _keys(component, 'key title kind unit channel_key rates')
            ChargeKind(component['kind'])
            if any(not isinstance(component[k], str) for k in ('key', 'title', 'unit')) or component['channel_key'] is not None and not isinstance(component['channel_key'], str):
                raise ValueError('Invalid imported component')
            for rate in component['rates']:
                _keys(rate, 'effective_from value')
                from datetime import date
                if date.fromisoformat(rate['effective_from']).isoformat() != rate['effective_from']:
                    raise ValueError('Invalid imported rate date')
                _number(rate['value'], True)
        for key in ('readings', 'previous_readings', 'quantities', 'metered_quantities'):
            values = correction[key]
            if values is None and key == 'metered_quantities':
                continue
            if not isinstance(values, list):
                raise ValueError('Imported values must be arrays')
            for value in values:
                _keys(value, 'key value')
                if not isinstance(value['key'], str):
                    raise ValueError('Invalid imported key')
                _number(value['value'], True)
            if len({v['key'] for v in values}) != len(values):
                raise ValueError('Duplicate imported key')
        if not isinstance(data['raw_source'], dict) or not isinstance(data['corrections'], list):
            raise ValueError('Invalid imported archive')
        for correction in data['corrections']:
            _keys(correction, 'plan_revision trusted_month')
            if type(correction['plan_revision']) is not int or correction['plan_revision'] < 1:
                raise ValueError('Invalid correction revision')
            from core.households import validate_month
            validate_month(correction['trusted_month'])
        return data
    except (ValueError, TypeError, KeyError, ArithmeticError) as error:
        raise HouseholdError('Invalid imported charge provenance') from error


def imported_details(charge):
    data = decode_imported_history(charge.provenance, charge.month)['detail']
    return HouseholdBillDetails(period=charge.month, service_key=charge.service_id, title=charge.title,
        account_number=charge.payment_account_text or '', billing_mode=BillingMode(data['billing_mode']),
        readings=tuple(MeterReadingSnapshot(r['channel_key'], r['title'], r['unit'], _number(r['value']), _number(r['previous'], True)) for r in data['readings']),
        lines=charge.lines, calculation_details=CalculationDetailsStatus(data['calculation_details']), calculated=charge.calculated, billed=charge.billed,
        active_channel_keys=tuple(data['active_channel_keys']), account_key=charge.account_id,
        reading_account_number=charge.submission_account_text or '', reading_account_key=data['reading_account_key'],
        episode_provenance=None if data['episode'] is None else decode_episode(data['episode'], charge.month),
        preset_key=charge.preset_key, household_id=charge.household_id, plan_id=charge.plan_id, quick_report_context=QuickReportContext(**data['quick_report_context']))



@dataclass(frozen=True)
class ImportedReadingSource:
    stream_id: str | None
    channel_id: str | None
    episode_id: str | None
    historical_episode: bool
    existing_stream: bool
    has_baseline: bool
    baseline_month: str | None
    cutover_opening_month: str | None
    label: str
    unit: str
    source_key: str
    value: Decimal
    role: str | None = None


def imported_reading_sources(conn, charge):
    """Translate frozen detail aliases through the exact completed migration."""
    payload = decode_imported_history(charge.provenance, charge.month)
    unavailable = tuple(ImportedReadingSource(
        None, None, None, False, False, False, None, None, reading['title'], reading['unit'],
        reading['channel_key'], _number(reading['value']),
    ) for reading in payload['detail']['readings'])
    try:
        manifest = json.loads(payload['raw_source']['manifest'])
        source_service = payload['detail']['quick_report_context']['service_key']
        mapping = next(service for service in manifest['services']
                       if service['service_id'] == charge.service_id
                       and service['household_id'] == charge.household_id
                       and service['source_service_key'] == source_service)
        migration = manifest['migration_id']
    except (KeyError, StopIteration, ValueError, TypeError):
        return unavailable
    approved = conn.execute(
        'SELECT 1 FROM household_migration_charge_facts f JOIN household_migration_runs r USING(migration_id) '
        'WHERE r.completed=1 AND f.migration_id=? AND f.household_id=? AND f.month=? AND f.service_id=?',
        (migration, charge.household_id, charge.month, charge.service_id),
    ).fetchone()
    if approved is None:
        return unavailable
    streams = {
        str(legacy): (stream['stream_id'], target, stream['mode'], stream.get('historical_episode'))
        for stream in manifest['streams'] if stream['household_id'] == charge.household_id
        for legacy, target in stream['channels'].items()
    }
    correction = payload['correction']
    keys = {component['key']: component['channel_key'] for component in correction['components']
            if component['kind'] == 'metered'}
    values = {item['key']: _number(item['value'], True) for item in correction['readings']}
    previous = {item['key']: _number(item['value'], True) for item in correction['previous_readings']}
    aliases = {}
    for component, channel, alias in conn.execute(
        'SELECT c.id,c.channel_id,m.key FROM tariff_components c '
        'JOIN meter_channels m ON m.id=c.channel_id WHERE c.service_key=?',
        (source_service,),
    ):
        role = keys.get(mapping['component_map'].get(str(component)))
        if role is not None and str(channel) in streams:
            source = streams[str(channel)]
            aliases.setdefault(alias, set()).add((str(channel), role, source[0], source[1]))
    result = []
    for reading in payload['detail']['readings']:
        value = _number(reading['value'])
        matches = aliases.get(reading['channel_key'], set())
        if len(matches) != 1:
            result.append(ImportedReadingSource(
                None, None, None, False, False, False, None, None,
                reading['title'], reading['unit'], reading['channel_key'], value,
            ))
            continue
        legacy, role, stream, channel = next(iter(matches))
        _, _, mode, historical = streams[legacy]
        episode_evidence = payload['detail']['episode']
        episode_id = None
        if episode_evidence:
            evidence = decode_episode(episode_evidence, charge.month)
            if evidence.stream.stream_id == stream and evidence.household_id == charge.household_id:
                episode_id = evidence.submission_episode_id
        baseline = previous.get(role) is not None or correction['metered_quantities'] is not None
        prior, latest = conn.execute(
            'SELECT max(CASE WHEN period<? THEN period END),max(period) '
            'FROM meter_readings WHERE channel_id=?',
            (charge.month, legacy),
        ).fetchone()
        stream_mapping = next(item for item in manifest['streams'] if item['stream_id'] == stream)
        original = conn.execute(
            'SELECT value FROM meter_readings WHERE channel_id=? AND period=?', (legacy, charge.month),
        ).fetchone()
        confirmed_opening = stream_mapping['baseline_confirmed'] and latest == charge.month
        opening_value = stream_mapping['opening_values'].get(channel)
        cutover_opening = manifest['cutover_month'] if (
            confirmed_opening and opening_value is not None and original is not None and Decimal(opening_value) == Decimal(original[0])
        ) else None
        result.append(ImportedReadingSource(
            stream, channel, episode_id, historical is not None, mode == 'existing',
            baseline and (values.get(role) == value or episode_id is not None),
            prior if previous.get(role) is not None else None,
            cutover_opening, reading['title'], reading['unit'], reading['channel_key'], value, role,
        ))
    return tuple(result)

def amend_imported_history(conn, charge, payload, changes):
    correction = payload['correction']
    detail = payload['detail']
    sources = imported_reading_sources(conn, charge)
    quantities = {}
    explicit = {q['key']: q for q in correction['metered_quantities'] or ()}
    previous = {q['key']: _number(q['value'], True) for q in correction['previous_readings']}
    for reading, value in changes.items():
        source = next(source for source in sources
                      if (source.stream_id, source.channel_id) == (reading.stream_id, reading.channel_id))
        saved = next(item for item in detail['readings'] if item['channel_key'] == source.source_key)
        baseline = previous.get(source.role)
        if baseline is None:
            baseline = _number(saved['previous'], True)
        components = {c['key'] for c in correction['components']
                      if c['kind'] == 'metered' and c['channel_key'] == source.role}
        if baseline is None and components - explicit.keys():
            # Existing-format imports can prove a delta with saved metered lines.
            quantities_by_key = {key: [] for key in components}
            for line in charge.lines:
                if line.component_key in quantities_by_key and line.quantity is not None:
                    quantities_by_key[line.component_key].append(line.quantity)
            totals = {sum(items, Decimal(0)) for items in quantities_by_key.values() if items}
            if reading.episode_id is None or not all(quantities_by_key.values()) or len(totals) != 1:
                raise HouseholdError('Missing or conflicting imported consumption baseline')
            baseline = reading.value - totals.pop()
            previous_item = next(item for item in correction['previous_readings'] if item['key'] == source.role)
            previous_item['value'] = str(baseline)
            saved['previous'] = str(baseline)
        if baseline is not None and value < baseline:
            raise HouseholdError('Reading precedes its baseline')
        saved['value'] = str(value)
        payload.setdefault('reading_amendments', {})[source.source_key] = str(value)
        for item in correction['readings']:
            if item['key'] == source.role:
                item['value'] = str(value)
        for key in components:
            if key in explicit:
                quantity = _number(explicit[key]['value']) + value - reading.value
                explicit[key]['value'] = str(quantity)
            elif baseline is not None:
                quantity = value - baseline
            else:
                raise HouseholdError('Missing imported consumption baseline')
            if quantity < 0:
                raise HouseholdError('Invalid corrected consumption')
            quantities[key] = quantity
        if detail['episode'] is not None:
            frozen = json.loads(detail['episode'])
            episode = next(e for e in frozen['episodes'] if e['episode_id'] == source.episode_id)
            endpoints = next(r['values'] for r in episode['readings'] if r['month'] == charge.month)
            next(v for v in endpoints if v['channel_id'] == reading.channel_id)['value'] = str(value)
            next(v for v in frozen['submission_readings'] if v['channel_key'] == source.source_key)['value'] = str(value)
            delta = value - reading.value
            channel_quantity = next(q for q in frozen['channel_quantities'] if q['key'] == reading.channel_id)
            channel_quantity['value'] = str(_number(channel_quantity['value']) + delta)
            components = {component[1] for component in frozen['components'] if component[4] == reading.channel_id}
            for item in frozen['metered_quantities']:
                if item['key'] in components:
                    item['value'] = str(_number(item['value']) + delta)
            detail['episode'] = json.dumps(frozen, sort_keys=True, separators=(',', ':'))
    payload['version'] = 2
    decode_imported_history(json.dumps(payload), charge.month)
    return quantities


def imported_calculation(row, proposed, raw):
    payload = decode_imported_history(raw, row['month'])
    frozen = payload['correction']
    rates = {c.key: c.rates for c in proposed.components}
    components = tuple(TariffComponentDefinition(c['key'], c['title'], ChargeKind(c['kind']), c['unit'], c['channel_key'], rates[c['key']]) for c in frozen['components'])
    definition = UtilityDefinition(row['service_id'], row['title'], BillingMode(frozen['billing_mode']), channels=tuple(MeterChannelDefinition(**c) for c in frozen['channels']), components=components)
    def values(key):
        return tuple(NamedValue(v['key'], _number(v['value'], True)) for v in frozen[key])
    calculation = calculate_utility_period(row['month'], definition, UtilityPeriodInput(row['service_id'], readings=values('readings'), quantities=values('quantities')), values('previous_readings'), metered_quantities=None if frozen['metered_quantities'] is None else values('metered_quantities'))
    if calculation is None:
        raise HouseholdError('Saved calculated charge has no calculation')
    return calculation, payload


def imported_projection(charge):
    """Reuse the frozen source desktop projection, with translated financial identity."""
    from core.services import PeriodUtility
    payload = decode_imported_history(charge.provenance, charge.month)
    saved = payload['raw_source'].get('projection')
    if saved is None:
        detail = imported_details(charge)
        description = ''
        mode = detail.billing_mode
        reading_key = detail.reading_account_key
    else:
        _keys(saved, 'key title description account_number account_key calculated billed billing_mode reading_account_number reading_account_key')
        if any(not isinstance(saved[k], str) for k in ('key', 'title', 'description', 'account_number', 'account_key', 'reading_account_number', 'reading_account_key')):
            raise HouseholdError('Invalid frozen desktop projection')
        description = saved['description']
        mode = BillingMode(saved['billing_mode'])
        reading_key = saved['reading_account_key']
    if payload['version'] == 2:
        from core.service_presets import BUILT_IN_PRESETS

        details = imported_details(charge)
        preset = next((item for item in BUILT_IN_PRESETS.all()
                       if item.key == payload['detail']['quick_report_context']['service_key']), None)
        if details.episode_provenance is not None:
            provenance = details.episode_provenance
            units = {channel.channel_id: channel.unit for channel in provenance.stream.channels}
            values = [f'{q.value} {units[q.key]}' for q in provenance.channel_quantities]
        else:
            channels = {channel.key: channel for channel in preset.channels} if preset else {}
            values = []
            for reading in details.readings:
                channel = channels.get(reading.channel_key)
                label = f'{reading.title} ' if len(details.active_channel_keys) > 1 else ''
                unit = f' {reading.unit}' if channel is not None and channel.show_unit else ''
                values.append(f'{label}{reading.value}{unit}')
            components = {c['key']: c for c in payload['correction']['components']}
            for quantity in payload['correction']['quantities']:
                unit = components[quantity['key']]['unit']
                values.append(f"{quantity['value']} {unit}".rstrip())
        description = ' '.join(part for part in (preset.reading_caption if preset else 'Показники:', ' | '.join(values)) if part)
    return PeriodUtility(charge.service_id, charge.title, description,
        charge.payment_account_text or '', charge.account_id, charge.calculated,
        charge.billed, mode, charge.submission_account_text or '', reading_key)
