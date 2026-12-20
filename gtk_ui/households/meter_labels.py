"""Household meter and register labels."""
# pyright: reportMissingImports=false


from presentation.household_display import (
    channel_labels,
    household_meter_captions,
)


def selectable_meter_streams(screen, installations):
    installed = {item.snapshot.stream.stream_id for item in installations if item.installed}
    return tuple(snapshot for snapshot in screen.streams
                 if not snapshot.episodes or snapshot.stream.stream_id in installed)


def meter_captions(screen, installations):
    names = {
        meter.snapshot.stream.stream_id: meter.name for meter in screen.meters
        if meter.origin == 'explicit' or meter.name != meter.snapshot.stream.stream_id
    }
    zones = {snapshot.stream.stream_id: channel_labels(snapshot.stream, named=snapshot.stream.stream_id in names)
             for snapshot in screen.streams}
    for item in installations:
        if not item.installed or not item.metadata.name:
            continue
        stream = item.snapshot.stream
        if item.metadata.name == stream.stream_id and item.revision == 0:
            continue
        names[stream.stream_id] = item.metadata.name
        zones[stream.stream_id] = {
            channel.channel_id: f'{name} ({channel.unit})'
            for channel, name in zip(stream.channels, item.metadata.zone_names, strict=True)
        }
    return household_meter_captions(screen.streams, names, fallback=lambda _stream, number: f'Лічильник №{number}'), zones


_METER_ERRORS = {
    'Expected a valid calendar month YYYY-MM': 'Вкажіть дійсний календарний місяць у форматі РРРР-ММ.',
    'Month precedes migration cutover': 'Вказаний місяць передує перенесенню даних оселі.',
    'Foreign stream': 'Лічильник недоступний у цій оселі.',
    'Stream is inactive; use lifecycle resumption': 'Облік за лічильником призупинено. Відновіть послугу.',
    'Duplicate opening stream': 'Вкажіть початкові показники кожного лічильника один раз.',
    'Legacy activated stream requires reviewed migration': 'Перевірте перенесення даних лічильника.',
    'Boundary precedes persisted stream history': 'Вказаний місяць передує збереженим показникам.',
    'Stream revision changed': 'Лічильник змінився. Відкрийте форму знову.',
    'Stream already has an open episode': 'Початкові показники вже збережено.',
    'Every endpoint must contain all stream channels': 'Вкажіть показники для всіх зон.',
    'Change interrupts recorded meter history': 'Зміна перериває збережену історію лічильника.',
    'Cannot submit the final meter period': 'Останній період обліку недоступний для подання.',
    'No eligible meter opening': 'Для цього лічильника неможливо додати початкові показники.',
}


def meter_error_message(error):
    message = str(error)
    if message in _METER_ERRORS:
        return _METER_ERRORS[message]
    for prefix in ('Change interrupts recorded meter history', 'Cannot submit the final meter period',
                   'No eligible meter opening'):
        if message.startswith(prefix + ' '):
            return _METER_ERRORS[prefix]
    return message
