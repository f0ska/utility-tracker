"""Dates and meter readings typed into household forms."""
from collections.abc import Hashable, Iterable
from datetime import date
from decimal import Decimal, InvalidOperation

from application.desktop.interfaces import DesktopWorkflows
from application.household_storage import (
    HouseholdStreamInput,
    HouseholdTerminalPreparation,
)
from core.households import HouseholdContext
from core.metering import ChannelValue
from presentation.views import Editor, FormArea

from .meter_labels import installation_labels, meter_title, tariff_channel_captions

# Stream, episode and channel of a reading that completes a meter.
EndpointKey = tuple[str, str, str]


def physical_date(editor: Editor, key: Hashable) -> date | None:
    raw = editor.text(key).strip()
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError as error:
        raise ValueError('Вкажіть дату у форматі РРРР-ММ-ДД.') from error


def reading(editor: Editor, key: Hashable) -> Decimal:
    try:
        return Decimal(editor.text(key).strip())
    except InvalidOperation as error:
        raise ValueError('Вкажіть числові показники для всіх зон.') from error


def endpoint_fields(
    editor: Editor, area: FormArea, workflows: DesktopWorkflows, context: HouseholdContext,
    preparation: HouseholdTerminalPreparation, draft: dict[EndpointKey, str],
) -> tuple[EndpointKey, ...]:
    """Add a field for each missing reading and return the field keys."""
    installs = {(item.snapshot.stream.stream_id, episode): item
                for item in workflows.meter_installations(context) for episode in item.episode_ids}
    captions = tariff_channel_captions(
        workflows, (service.service_id for service, _, _ in preparation.services), preparation.month,
    )
    keys = tuple((stream, endpoint.episode_id, endpoint.channel_id) for stream, endpoint in preparation.endpoints)
    for key in keys:
        stream, episode, channel_id = key
        item = installs[stream, episode]
        caption = captions.get((stream, channel_id)) or installation_labels(item)[channel_id]
        editor.entry(key, f'{meter_title(item)} · {caption}', draft.get(key, ''), area=area)
    return keys


def endpoint_readings(editor: Editor, keys: Iterable[EndpointKey]) -> tuple[HouseholdStreamInput, ...]:
    return tuple(HouseholdStreamInput(stream, episode, (ChannelValue(channel, reading(editor, key)),))
                 for key in keys for stream, episode, channel in (key,))
