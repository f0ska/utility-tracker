"""Pure human-readable household tariff and physical-meter labels."""
import json
from collections.abc import Iterator

from application.desktop.support import distinct_labels
from core.catalog import ChargeKind, TariffComponentDefinition
from core.households import HouseholdPlan
from core.metering import MeasurementStream
from core.metering_records import StreamSnapshot


def channel_labels(stream: MeasurementStream, *, named: bool = False) -> dict[str, str]:
    """Keep identities as keys; disambiguate equal visible channel descriptions."""
    roles = {'main': 'Основний', 'night': 'Ніч', 'day': 'День'}
    descriptions = [f'{roles.get(c.role, c.role if named else "Канал")} ({c.unit})' for c in stream.channels]
    return distinct_labels(list(zip((channel.channel_id for channel in stream.channels), descriptions, strict=True)))


def household_meter_captions(streams: tuple[StreamSnapshot, ...], names: dict[str, str]) -> dict[str, str]:
    return distinct_labels([
        (snapshot.stream.stream_id, names.get(snapshot.stream.stream_id) or f'Лічильник №{number}')
        for number, snapshot in enumerate(streams, 1)
    ])


def tariff_components_with_currency(plan: HouseholdPlan) -> Iterator[tuple[TariffComponentDefinition, str]]:
    units = dict(json.loads(plan.structure_signature)['channels'])
    for component in plan.components:
        unit = component.unit or units.get(component.channel_key, '')
        currency = 'грн/місяць' if component.kind is ChargeKind.FIXED else f'грн/{unit}' if unit else 'грн'
        yield component, currency
