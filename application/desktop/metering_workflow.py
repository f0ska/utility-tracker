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
        return HouseholdMeteringScreen(self.selection.context, selected,
            tuple(services),
            streams, tuple(MeteringSource(s.stream.stream_id, c.channel_id, f'{m.name + ": " if m.name else ""}{c.role} ({c.unit})', c.unit) for m in meters for s in (m.snapshot,) for c in s.stream.channels), meters)
