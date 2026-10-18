"""Versioned saved measurement facts; decoding fails closed before any correction."""
import json
from dataclasses import asdict
from decimal import Decimal, InvalidOperation

from core.metering import (
    ChannelValue,
    MeasurementChannel,
    MeasurementStream,
    MeterBoundary,
    MeterEpisode,
    MonthlyReading,
    calculate_monthly_consumption,
)
from core.period_workflow import (
    EpisodeChargeProvenance,
    MeterReadingSnapshot,
    NamedValue,
    PeriodCalculationError,
    validate_period,
)
from db_metering import enabled


def _number(raw):
    if not isinstance(raw, str):
        raise ValueError('Decimal text required')
    number = Decimal(raw)
    if not number.is_finite() or number < 0:
        raise ValueError('Invalid quantity')
    return number


def _text(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('Identity text required')
    return raw


def _keys(raw, keys):
    if not isinstance(raw, dict) or set(raw) != set(keys.split()):
        raise ValueError('Invalid provenance fields')
    return raw


def _values(raw):
    values = tuple(ChannelValue(_text(v['channel_id']), _number(v['value'])) for v in raw
                   if _keys(v, 'channel_id value'))
    if len({v.channel_id for v in values}) != len(values):
        raise ValueError('Duplicate channel')
    return values


def _boundary(raw):
    _keys(raw, 'month sequence')
    validate_period(raw['month'])
    if type(raw['sequence']) is not int or raw['sequence'] < 0:
        raise ValueError('Invalid boundary')
    return MeterBoundary(raw['month'], raw['sequence'])


def encode_episode(payload: EpisodeChargeProvenance, period: str) -> str:
    encoded = json.dumps(asdict(payload), default=lambda value: str(value) if isinstance(value, Decimal) else value,
                         sort_keys=True, separators=(',', ':'))
    decode_episode(encoded, period)
    return encoded


def decode_episode(raw: str, period: str) -> EpisodeChargeProvenance:
    try:
        data = _keys(json.loads(raw), 'household_id stream episodes first_month revision components channel_aliases channel_quantities metered_quantities submission_episode_id submission_readings')
        stream_data = _keys(data['stream'], 'stream_id household_id channels')
        stream = MeasurementStream(_text(stream_data['stream_id']), _text(stream_data['household_id']), tuple(
            MeasurementChannel(_text(c['channel_id']), _text(c['role']), _text(c['unit']))
            for c in stream_data['channels'] if _keys(c, 'channel_id role unit')))
        if _text(data['household_id']) != stream.household_id:
            raise ValueError('Wrong household')
        validate_period(data['first_month'])
        if data['first_month'] > period or type(data['revision']) is not int or data['revision'] < 1:
            raise ValueError('Invalid activation')
        episodes = []
        for e in data['episodes']:
            _keys(e, 'episode_id stream_id opening opening_values closing closing_values readings')
            episodes.append(MeterEpisode(_text(e['episode_id']), _text(e['stream_id']), _boundary(e['opening']), _values(e['opening_values']),
                                         None if e['closing'] is None else _boundary(e['closing']),
                                         None if e['closing_values'] is None else _values(e['closing_values']),
                                         tuple(MonthlyReading(r['month'], _values(r['values'])) for r in e['readings'] if _keys(r, 'month values'))))
        components = []
        for identity, key, kind, channel, source in data['components']:
            if type(identity) is not int or identity < 1 or kind not in ('metered', 'quantity', 'fixed') or (channel is not None and type(channel) is not int):
                raise ValueError('Invalid component')
            components.append((identity, _text(key), kind, channel, None if source is None else _text(source)))
        if len({c[0] for c in components}) != len(components) or len({c[1] for c in components}) != len(components):
            raise ValueError('Duplicate component')
        def quantities(items):
            result = tuple(NamedValue(_text(v['key']), _number(v['value'])) for v in items if _keys(v, 'key value'))
            if len({v.key for v in result}) != len(result):
                raise ValueError('Duplicate quantity')
            return result
        aliases = []
        for identity, key, title, unit, source in data['channel_aliases']:
            if type(identity) is not int or identity < 1:
                raise ValueError('Invalid channel identity')
            aliases.append((identity, _text(key), _text(title), _text(unit), _text(source)))
        if any(len({a[index] for a in aliases}) != len(aliases) for index in (0, 1, 4)):
            raise ValueError('Duplicate channel alias')
        if {a[4] for a in aliases} != {c.channel_id for c in stream.channels}:
            raise ValueError('Incomplete channel aliases')
        bindings = {a[0]: a[4] for a in aliases}
        if any(bindings.get(c[3]) != c[4] for c in components if c[2] == 'metered'):
            raise ValueError('Incompatible saved component bindings')
        channel_quantities = quantities(data['channel_quantities'])
        metered_quantities = quantities(data['metered_quantities'])
        result = calculate_monthly_consumption(stream, tuple(episodes), period)
        if {c.channel_id: c.quantity for c in result.channels} != {q.key: q.value for q in channel_quantities} or result.missing_endpoints:
            raise ValueError('Incomplete or inconsistent saved consumption')
        if {c[1] for c in components if c[2] == 'metered'} != {q.key for q in metered_quantities}:
            raise ValueError('Incomplete component quantities')
        channel_values = {q.key: q.value for q in channel_quantities}
        if {c[1]: channel_values[c[4]] for c in components if c[2] == 'metered'} != {q.key:q.value for q in metered_quantities}:
            raise ValueError('Conflicting bound quantities')
        readings = []
        for r in data['submission_readings']:
            _keys(r, 'channel_key title unit value previous')
            if r['previous'] is not None:
                raise ValueError('A submission endpoint cannot encode a cross-episode delta')
            readings.append(MeterReadingSnapshot(_text(r['channel_key']), _text(r['title']), _text(r['unit']), _number(r['value']), None))
        if len({r.channel_key for r in readings}) != len(readings):
            raise ValueError('Duplicate submission endpoint')
        if any(e.opening.month < data['first_month'] for e in episodes):
            raise ValueError('Episode precedes activation')
        active = next((e for e in episodes if e.opening.month <= period and (e.closing is None or e.closing.month > period)), None)
        alias_keys = {a[4]: a[1] for a in aliases}
        expected = {} if active is None else {alias_keys[v.channel_id]: v.value for r in active.readings if r.month == period for v in r.values}
        if data['submission_episode_id'] != (active.episode_id if active else None) or {r.channel_key:r.value for r in readings} != expected:
            raise ValueError('Invalid submitted endpoint provenance')
        return EpisodeChargeProvenance(stream.household_id, stream, tuple(episodes), data['first_month'], data['revision'], tuple(components), tuple(aliases), channel_quantities, metered_quantities, data['submission_episode_id'], tuple(readings))
    except (ValueError, TypeError, KeyError, InvalidOperation, AttributeError) as error:
        raise PeriodCalculationError('Malformed or unsupported episode provenance') from error


def read_episode(conn, period, service_key):
    if not enabled(conn):
        return None
    row = conn.execute('SELECT * FROM metering_charge_provenance WHERE period=? AND service_key=?', (period, service_key)).fetchone()
    if row is None:
        return None  # Pre-feature means legacy, regardless of today's activation.
    if row['payload_version'] != 1 or row['source_kind'] not in ('legacy', 'episodes'):
        raise PeriodCalculationError('Unsupported calculation provenance')
    if row['source_kind'] == 'legacy':
        if row['payload'] != '{}':
            raise PeriodCalculationError('Malformed legacy provenance')
        return None
    return decode_episode(row['payload'], period)
