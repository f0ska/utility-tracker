"""Household meter and register labels."""
# pyright: reportMissingImports=false


from presentation.household_display import (
    channel_labels,
    household_meter_captions,
)


def meter_captions(screen):
    names = {
        meter.snapshot.stream.stream_id: meter.name for meter in screen.meters
        if meter.origin == 'explicit' or meter.name != meter.snapshot.stream.stream_id
    }
    return household_meter_captions(screen.streams, names), {
        snapshot.stream.stream_id: channel_labels(snapshot.stream, named=snapshot.stream.stream_id in names)
        for snapshot in screen.streams
    }
