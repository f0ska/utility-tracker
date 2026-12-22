"""Household meter and register labels."""
# pyright: reportMissingImports=false


from presentation.household_display import (
    channel_labels,
    household_meter_captions,
)


def installation_labels(item):
    channels = item.snapshot.stream.channels
    if item.catalog_service_id is not None:
        return {channel.channel_id: f'Зона {channel.role}'
                for channel in sorted(channels, key=lambda channel: int(channel.role))}
    return {channel.channel_id: f'{name} ({channel.unit})'
            for channel, name in zip(channels, item.metadata.zone_names, strict=True)}


def meter_captions(screen, installations):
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
    return household_meter_captions(screen.streams, names, fallback=lambda _stream, number: f'Лічильник №{number}'), zones


def tariff_channel_captions(workflows, service_ids, month):
    captions = {}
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
