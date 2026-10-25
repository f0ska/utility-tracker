"""Validated frozen legacy projections and correction inputs for imported bills."""
import json
from dataclasses import asdict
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
        data = _keys(json.loads(raw), 'source_kind version detail correction raw_source calculated_eligible corrections')
        if data['source_kind'] != SOURCE_KIND or type(data['version']) is not int or data['version'] != 1 or type(data['calculated_eligible']) is not bool:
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
    return PeriodUtility(charge.service_id, charge.title, description,
        charge.payment_account_text or '', charge.account_id, charge.calculated,
        charge.billed, mode, charge.submission_account_text or '', reading_key)
