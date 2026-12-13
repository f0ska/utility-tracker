"""Deterministic JSON for SQLite migration evidence and records."""
import json
from decimal import Decimal


def encode_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=lambda v: str(v) if isinstance(v, Decimal) else v.value)
