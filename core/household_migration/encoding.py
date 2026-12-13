"""Canonical typed values, digests, and duplicate-free JSON objects."""
import hashlib
import json
from decimal import Decimal, InvalidOperation

from core.household_migration.records import MigrationError


def canonical_value(value: object) -> object:
    """Typed serialization preserves NULL, integer/float distinction and Decimal scale."""
    if value is None:
        return ['null']
    if isinstance(value, bool):
        return ['bool', value]
    if isinstance(value, int):
        return ['int', str(value)]
    if isinstance(value, float):
        if not Decimal(str(value)).is_finite():
            raise MigrationError('Nonfinite source float')
        return ['float', value.hex()]
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise MigrationError('Nonfinite source Decimal')
        return ['decimal', str(value)]
    if isinstance(value, str):
        return ['text', value]
    if isinstance(value, bytes):
        return ['blob', value.hex()]
    if isinstance(value, (tuple, list)):
        return ['sequence', [canonical_value(item) for item in value]]
    raise MigrationError(f'Unsupported canonical value type: {type(value).__name__}')


def canonical_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(canonical_value(value), ensure_ascii=False,
                                    separators=(',', ':')).encode()).hexdigest()


def unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise MigrationError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def parse_saved_decimal(text: str | None) -> Decimal:
    try:
        number = Decimal(text) if isinstance(text, str) else Decimal('NaN')
    except InvalidOperation as error:
        raise MigrationError('Invalid saved Decimal text') from error
    if not number.is_finite() or number < 0:
        raise MigrationError('Saved quantity/endpoint must be finite and nonnegative')
    return number
