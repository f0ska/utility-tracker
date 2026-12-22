"""Shared metering management and retained automatic-month forms."""

from application.desktop.contract import (
    ConflictError,
)
from application.desktop.metering_contract import (
    MeteringSource,
)


class DesktopHouseholdMeteringProjection:
    """Household meter navigation reads only the shared household capabilities."""
    def __init__(self, selection):
        self.selection = selection

    def screen(self, household_id=None):
        from application.desktop.metering_contract import (
            HouseholdMeteringScreen,
            HouseholdMeterService,
        )
        from core.service_presets import BUILT_IN_PRESETS

        selected = self.selection.require_context(self.selection.context)
        if household_id is not None and household_id != selected:
            raise ConflictError('Оберіть оселю через перемикач робочого простору')
        meters = self.selection.list_meters()
        streams = tuple(m.snapshot for m in meters)
        services = []
        for record in self.selection.storage.list_metering_service_configurations(selected):
            preset = None
            if record.origin == 'legacy':
                try:
                    candidate = BUILT_IN_PRESETS.get(record.service.preset_key)
                except ValueError:
                    candidate = None
                if candidate is not None and candidate.version == record.service.preset_version:
                    preset = candidate
            services.append(HouseholdMeterService(record.service, preset, record.service_type,
                record.origin, record.has_explicit_measurement))
        sources = []
        for meter in meters:
            stream = meter.snapshot.stream
            channels = stream.channels
            if meter.catalog_service_id is not None:
                channels = sorted(channels, key=lambda channel: int(channel.role))
            for channel in channels:
                if meter.catalog_service_id is not None:
                    label, unit = f'Зона {channel.role}', ''
                else:
                    label, unit = f'{channel.role} ({channel.unit})', channel.unit
                if meter.name:
                    label = f'{meter.name}: {label}'
                sources.append(MeteringSource(stream.stream_id, channel.channel_id, label, unit))
        return HouseholdMeteringScreen(self.selection.context, selected, tuple(services), streams, tuple(sources), meters)
