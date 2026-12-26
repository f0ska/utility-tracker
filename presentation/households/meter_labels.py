"""Visible names of household meters and their zones."""
from collections.abc import Iterable

from application.desktop.interfaces import DesktopWorkflows
from application.desktop.metering_contract import HouseholdMeteringScreen
from application.household_storage import MeterInstallation
from presentation.household_display import (
    channel_labels,
    household_meter_captions,
)


def meter_title(item: MeterInstallation) -> str:
    name = item.metadata.name
    return 'Лічильник' if not name or (name == item.snapshot.stream.stream_id and item.revision == 0) else name


def installation_labels(item: MeterInstallation) -> dict[str, str]:
    channels = item.snapshot.stream.channels
    if item.catalog_service_id is not None:
        return {channel.channel_id: f'Зона {channel.role}'
                for channel in sorted(channels, key=lambda channel: int(channel.role))}
    return {channel.channel_id: f'{name} ({channel.unit})'
            for channel, name in zip(channels, item.metadata.zone_names, strict=True)}


def meter_captions(
    screen: HouseholdMeteringScreen, installations: Iterable[MeterInstallation],
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    names = {
        meter.snapshot.stream.stream_id: meter.name for meter in screen.meters
        if meter.origin == 'explicit' or meter.name != meter.snapshot.stream.stream_id
    }
    zones = {snapshot.stream.stream_id: channel_labels(snapshot.stream, named=snapshot.stream.stream_id in names)
             for snapshot in screen.streams}
    for item in installations:
        stream = item.snapshot.stream
        zones[stream.stream_id] = installation_labels(item)
        if item.installed and item.metadata.name and (item.metadata.name != stream.stream_id or item.revision):
            names[stream.stream_id] = item.metadata.name
    return household_meter_captions(screen.streams, names), zones


def tariff_channel_captions(
    workflows: DesktopWorkflows, service_ids: Iterable[str], month: str,
) -> dict[tuple[str, str], str]:
    captions: dict[tuple[str, str], str] = {}
    plans = None
    for identity in service_ids:
        resolved = workflows.resolve_service(identity, month)
        if resolved.service.catalog_service_id is None or resolved.plan is None:
            continue
        if plans is None:
            plans = {plan.plan_id: plan for plan in workflows.list_service_tariff_plans()}
        plan = plans.get(resolved.plan.plan_id)
        if plan is None:
            continue
        roles = {role.role_key: role for role in plan.measurement_roles}
        for binding in resolved.measurement_bindings or ():
            role = roles.get(binding.role_key)
            if role is not None:
                for source in binding.sources:
                    captions.setdefault((source.stream_id, source.channel_id), f'{role.title} ({role.unit})')
    return captions
