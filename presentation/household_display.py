"""Pure human-readable household tariff and physical-meter labels."""
import json
from collections import Counter

from core.catalog import ChargeKind
from core.households import HouseholdPlan
from core.metering import MeasurementStream
from core.metering_records import StreamSnapshot


def channel_labels(stream: MeasurementStream) -> dict[str, str]:
    """Keep identities as keys; disambiguate equal visible channel descriptions."""
    roles = {'main': 'Основний', 'night': 'Ніч', 'day': 'День'}
    descriptions = [f'{roles.get(c.role, "Канал")} ({c.unit})' for c in stream.channels]
    totals = Counter(descriptions)
    seen: Counter[str] = Counter()
    result = {}
    for channel, description in zip(stream.channels, descriptions, strict=True):
        seen[description] += 1
        suffix = f' №{seen[description]}' if totals[description] > 1 else ''
        result[channel.channel_id] = description + suffix
    return result


def stream_label(stream: MeasurementStream, number: int) -> str:
    return f'Потік №{number} · ' + ', '.join(channel_labels(stream).values())


def episode_history(snapshot: StreamSnapshot) -> str:
    labels = channel_labels(snapshot.stream)
    lines = []
    for number, episode in enumerate(snapshot.episodes, 1):
        opening = ', '.join(f'{labels[v.channel_id]}: {v.value}' for v in episode.opening_values)
        closing = ', '.join(f'{labels[v.channel_id]}: {v.value}' for v in episode.closing_values or ())
        end = f'{episode.closing.month} ({closing})' if episode.closing else 'відкритий'
        lines.append(f'Епізод №{number}: {episode.opening.month} ({opening}) → {end}')
    return '\n'.join(lines)


def tariff_schedule(plan: HouseholdPlan) -> str:
    """Show every stored dated rate, preserving Decimal precision and unset values."""
    units = dict(json.loads(plan.structure_signature)['channels'])
    lines = []
    for component in plan.components:
        unit = component.unit or units.get(component.channel_key, '')
        currency = 'грн/місяць' if component.kind is ChargeKind.FIXED else f'грн/{unit}' if unit else 'грн'
        schedule = '; '.join(
            f'{rate.effective_from}: {rate.value if rate.value is not None else "не задано"} {currency}'
            for rate in component.rates
        ) or f'не задано ({currency})'
        lines.append(f'{component.title}: {schedule}')
    return '\n'.join(lines)


def distinct_labels(items: list[tuple[str, str]]) -> dict[str, str]:
    """Keep equal visible names distinguishable without displaying identifiers."""
    totals = Counter(value for _, value in items)
    seen: Counter[str] = Counter()
    result = {}
    for key, value in items:
        seen[value] += 1
        result[key] = value + (f' №{seen[value]}' if totals[value] > 1 else '')
    return result
