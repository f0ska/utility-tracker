from collections import Counter
from dataclasses import replace

from application.desktop.contract import (
    ConflictError,
    DecimalField,
    FieldProblem,
    MutationResult,
    PeriodForm,
    PeriodFormMode,
    RefreshTarget,
    UtilityFieldGroup,
    ValidationError,
)
from application.desktop.support import parse_decimal
from core.metering import MeteringError
from core.period_workflow import (
    AmountUpdate,
    PeriodCalculationError,
    UtilityPeriodInput,
)


class DesktopHouseholdPeriodWorkflow:
    """Desktop fields retain the complete scoped editor, including stream state."""
    def __init__(self, selection):
        self.selection = selection

    def _domain_operation(self, operation, argument):
        from core.households import HouseholdConflictError, HouseholdError

        try:
            return operation(argument)
        except HouseholdConflictError as error:
            raise ConflictError('Стан оселі змінився; відкрийте форму знову') from error
        except MeteringError as error:
            raise ValidationError('Показники лічильника некоректні або зменшуються') from error
        except PeriodCalculationError as error:
            if str(error) == 'Complete current episode endpoints required':
                raise ValidationError('Заповніть усі поточні показники лічильника') from error
            raise ConflictError('Не вдалося зберегти показники через конфлікт даних') from error
        except HouseholdError as error:
            raise ValidationError('Дані місяця оселі некоректні або неповні') from error

    def period_form(self, period=None, *, installation_labels=False, amend=False):
        return self._domain_operation(lambda month: self._period_form(month, installation_labels, amend), period)

    def submit_period(self, command):
        return self._domain_operation(self._submit_period, command)

    def _period_form(self, period, installation_labels, amend):

        retained = self.selection.month_form(period, amend=amend)
        editor = retained.editor
        if editor.period_revision is not None or editor.unavailable_reason:
            return self._saved_form(retained, installation_labels)
        from core.service_presets import BUILT_IN_PRESETS

        terminals = dict(editor.terminal_blockers)
        installations = set(editor.installation_blockers)
        stream_dates = dict(editor.stream_dates)
        service_dates = dict(editor.service_dates)
        pending = {}
        for stream, endpoint in editor.pending_readings:
            pending.setdefault((stream, endpoint.channel_id), {})[endpoint.kind] = endpoint

        def stream_lock(stream):
            if stream in terminals:
                return f'Спочатку подайте кінцеві показники за {terminals[stream]} у розділі «Лічильники».'
            if stream in installations:
                return 'Спочатку підтвердьте встановлення або початкові показники в розділі «Лічильники».'
            if stream not in editor.eligible_streams:
                return self._opens_on(stream_dates.get(stream))

        snapshots = {s.stream.stream_id: s for s in editor.streams}
        zone_labels = {}
        meter_names = {}
        if installation_labels:
            for installation in self.selection.meter_installations(retained.context):
                stream = installation.snapshot.stream
                if stream.stream_id not in snapshots:
                    continue
                for episode_id in installation.episode_ids:
                    name = installation.metadata.name
                    if name and (name != stream.stream_id or installation.revision != 0):
                        meter_names[episode_id] = name
                    if installation.catalog_service_id is None and len(stream.channels) > 1:
                        zone_labels[episode_id] = dict(zip(
                            (channel.channel_id for channel in stream.channels),
                            installation.metadata.zone_names,
                            strict=True,
                        ))
        tariff_roles = {service: {role.role_key: role for role in roles}
                        for service, roles in editor.tariff_reading_roles}
        owners = {}
        consumers = {stream_id: [] for stream_id in snapshots}
        ordered = {}

        def preset_for(service):
            plan = service.plan
            key = service.service.preset_key
            if service.effective_catalog_service_id is not None or plan is None or key is None or plan.structure_signature == 'service' or plan.structure_signature.startswith('utility:'):
                return None
            return BUILT_IN_PRESETS.get(key)

        def components(service):
            if service.plan is None:
                return ()
            preset = preset_for(service)
            if preset is None:
                return service.plan.components
            order = {c.key: c.sort_order for c in preset.components}
            return sorted(service.plan.components, key=lambda c: order.get(c.key, len(order)))

        for service in editor.services:
            service_id = service.service.service_id
            bindings = [b for c in components(service) for b in service.bindings
                        if b.component_key == c.key]
            ordered[service_id] = []
            for binding in bindings:
                stream_id = binding.stream_id
                if service_id not in consumers[stream_id]:
                    consumers[stream_id].append(service_id)
                if stream_id not in owners:
                    owners[stream_id] = service_id
                    ordered[service_id].append(stream_id)

        quantities = {q.service_id: {v.key: v.value for v in q.values} for q in editor.quantity_values}
        titles = {s.service.service_id: s.service.title for s in editor.services}
        groups = []
        can_save_without_values = not editor.services and editor.opening_arrived
        for service in editor.services:
            service_id = service.service.service_id
            preset = preset_for(service)
            catalogue = service.effective_catalog_service_id is not None
            channels = []
            for stream_id in ordered[service_id]:
                snapshot = snapshots[stream_id]
                bindings = [b for c in components(service) for b in service.bindings
                            if b.component_key == c.key and b.stream_id == stream_id]
                channel_ids = list(dict.fromkeys(b.channel_id for b in bindings))
                channel_ids.extend(c.channel_id for c in snapshot.stream.channels if c.channel_id not in channel_ids)
                captions = {}
                if catalogue:
                    channel_by_id = {channel.channel_id: channel for channel in snapshot.stream.channels}
                    channel_ids.sort(key=lambda channel_id: int(channel_by_id[channel_id].role))
                    roles_by_component = {c.key: c.channel_key for c in components(service)}
                    captions = {
                        binding.channel_id: tariff_roles[service_id][roles_by_component[binding.component_key]]
                        for binding in bindings
                    }
                for channel_id in channel_ids:
                    channel = next(c for c in snapshot.stream.channels if c.channel_id == channel_id)
                    if catalogue:
                        caption = captions.get(channel_id)
                        label, unit = (caption.title, caption.unit) if caption else (f'Зона {channel.role}', '')
                        channels.append((snapshot, channel, label, unit))
                        continue
                    label = None
                    if preset is not None and preset.version == service.service.preset_version:
                        for binding in bindings:
                            component = next(c for c in service.plan.components if c.key == binding.component_key)
                            if binding.channel_id == channel_id:
                                match = next((c for c in preset.channels if c.key == component.channel_key
                                              and channel.role in (c.key, c.title) and channel.unit == c.unit), None)
                                if match:
                                    label = match.title
                                    break
                    label = label or {'night': 'Ніч', 'day': 'День', 'main': 'Основний'}.get(channel.role)
                    label = label or (channel.role.replace('_', ' ').strip().capitalize() if channel.role else 'Канал')
                    channels.append((snapshot, channel, label, channel.unit))
            counts = {label: sum(1 for _, _, other, _ in channels if other == label) for _, _, label, _ in channels}
            numbers = {}
            fields = []
            stream_numbers = {stream_id: number for number, stream_id in enumerate(ordered[service_id], 1)}
            for snapshot, channel, label, unit in channels:
                if not catalogue and counts[label] > 1:
                    numbers[label] = numbers.get(label, 0) + 1
                    label = f'{label} {numbers[label]}'
                stream = snapshot.stream.stream_id
                missing = pending.get((stream, channel.channel_id), {})
                endpoint = missing.get('current_month') or missing.get('previous_month')
                if endpoint is None:
                    continue
                lock = stream_lock(stream)
                if 'previous_month' in missing and lock is None:
                    lock = 'Бракує початкового показника. Перевірте дані в розділі «Лічильники».'
                zone = zone_labels.get(endpoint.episode_id, {}).get(channel.channel_id) or label
                if (catalogue or installation_labels) and len(stream_numbers) > 1:
                    name = meter_names.get(endpoint.episode_id, 'Лічильник')
                    zone = f'{name} №{stream_numbers[stream]} · {zone}'
                fields.append(DecimalField(
                    self._pending_field_key(stream, endpoint), zone, unit, None, False, lock is None, lock,
                ))
            if installation_labels:
                caption_counts = Counter((field.label, field.unit) for field in fields)
                reserved = set(caption_counts)
                for index, field in enumerate(fields):
                    if caption_counts[field.label, field.unit] == 1:
                        continue
                    number = 1
                    while (f'{field.label} №{number}', field.unit) in reserved:
                        number += 1
                    label = f'{field.label} №{number}'
                    reserved.add((label, field.unit))
                    fields[index] = replace(field, label=label)
            fields.extend(
                DecimalField(f'{service_id}.quantity.{c.key}', c.title, c.unit,
                             quantities[service_id].get(c.key), False, False,
                             'Значення з налаштувань послуги')
                for c in components(service) if c.kind.value == 'quantity'
            )
            required_streams = {binding.stream_id for binding in service.bindings}
            blocked = required_streams & (terminals.keys() | installations)
            if service.assignment.billing_method == 'monthly_amount':
                lock = next((stream_lock(stream) for stream in sorted(blocked)), None)
                if lock is None and service_id not in editor.eligible_services:
                    lock = self._opens_on(service_dates.get(service_id))
                fields.append(DecimalField(
                    f'{service_id}.billed', 'Сума від постачальника', 'грн', None, False, lock is None, lock,
                ))
            elif not blocked and not any(stream in required_streams for stream, _ in pending):
                can_save_without_values |= service_id in editor.eligible_services
            others = list(dict.fromkeys(other for stream_id in ordered[service_id]
                                        for other in consumers[stream_id] if other != service_id))
            hint = 'Спільне джерело: ' + ', '.join(titles[other] for other in others) if others else None
            if fields:
                groups.append(UtilityFieldGroup(service_id, service.service.title, tuple(fields),
                                                any(field.editable for field in fields), hint))
        return PeriodForm(
            editor.month, PeriodFormMode.CREATE, tuple(groups), (retained,), retained.context,
            unavailable_reason=self._opens_on(editor.opening_date) if not editor.opening_arrived else None,
            can_save_without_values=can_save_without_values,
            entry_hint='Заповніть доступні поля. Порожні поля можна доповнити пізніше.',
        )

    @staticmethod
    def _opens_on(day):
        return f'Доступно з {day:%d.%m.%Y}' if day is not None else 'Подання показника недоступне'

    @staticmethod
    def _pending_field_key(stream, endpoint):
        return f'stream.{stream}.{endpoint.month}.{endpoint.channel_id}'

    def _saved_form(self, retained, installation_labels):
        editor = retained.editor
        reason = 'Місяць закритий для виправлення показників' if editor.month != editor.open_month else None
        stream_dates = dict(editor.stream_dates)
        labels = {}
        meter_names = {}
        if installation_labels:
            for installation in self.selection.meter_installations(retained.context):
                stream = installation.snapshot.stream
                name = installation.metadata.name
                if name and (name != stream.stream_id or installation.revision != 0):
                    meter_names.update(dict.fromkeys(installation.episode_ids, name))
                if installation.catalog_service_id is None and len(stream.channels) > 1:
                    zones = dict(zip(
                        (channel.channel_id for channel in installation.snapshot.stream.channels),
                        installation.metadata.zone_names,
                        strict=True,
                    ))
                    labels.update((episode, zones) for episode in installation.episode_ids)
        fields = {}
        titles: dict[str | None, str] = {charge.service_id: charge.title for charge in editor.saved_charges}
        titles[None] = 'Показники без нарахування'
        shared_services = {}
        stream_numbers = {}
        for reading in editor.saved_readings:
            numbers = stream_numbers.setdefault((reading.service_ids or (None,))[0], {})
            numbers.setdefault(reading.stream_id, len(numbers) + 1)
        for reading in editor.saved_readings:
            lock = reason or reading.lock_reason
            if lock == 'Показник ще недоступний для подання':
                lock = self._opens_on(stream_dates.get(reading.stream_id))
            editable = retained.amend and lock is None
            label: str = reading.label
            if not reading.service_ids:
                label = {'night': 'Ніч', 'day': 'День', 'main': 'Основний'}.get(label) or label
            name = meter_names.get(reading.episode_id)
            if not reading.tariff_caption:
                label = labels.get(reading.episode_id, {}).get(reading.channel_id) or label
            service_id, *others = reading.service_ids or (None,)
            numbers = stream_numbers[service_id]
            if (reading.tariff_caption or installation_labels) and len(numbers) > 1:
                label = f'{name or "Лічильник"} №{numbers[reading.stream_id]} · {label}'
            elif name and not reading.tariff_caption:
                label = f'{name} · {label}'
            if installation_labels and others:
                shared_services.setdefault(service_id, {}).update(
                    (other, titles[other]) for other in others
                )
            fields.setdefault(service_id, []).append(DecimalField(
                self._saved_field_key(editor.month, reading),
                label, reading.unit,
                reading.value, False, editable, lock,
            ))
        groups = tuple(
            UtilityFieldGroup(service_id or 'pending', titles[service_id], tuple(group_fields),
                              any(field.editable for field in group_fields),
                              reading_status=(
                                  'Спільні показники: ' + ', '.join(shared_services[service_id].values())
                                  if service_id in shared_services else None
                              ))
            for service_id, group_fields in fields.items()
        )
        return PeriodForm(
            editor.month, PeriodFormMode.AMEND, groups, (retained,), retained.context,
            unavailable_reason=editor.unavailable_reason or reason,
        )

    @staticmethod
    def _saved_field_key(month, reading):
        return f'stream.{reading.stream_id}.{month}.{reading.channel_id}.{reading.episode_id or ""}.{reading.observation_kind}'

    @staticmethod
    def _field_names(form):
        return {field.key: f'{group.title} · {field.label}' for group in form.groups for field in group.fields}

    def _submit_amendment(self, retained, fresh, raw_values):
        from application.household_storage import HouseholdStreamInput
        from core.metering import ChannelValue

        fields = {field.key: field for group in fresh.groups for field in group.fields}
        names = self._field_names(fresh)
        if not retained.amend or set(raw_values) - fields.keys():
            raise ValidationError('Невідомі або недоступні поля місяця')
        changes = {}
        for reading in retained.editor.saved_readings:
            key = self._saved_field_key(fresh.period, reading)
            if key not in raw_values:
                continue
            value = parse_decimal(raw_values[key], key, names[key])
            if value is None or value == reading.value:
                continue
            if not fields[key].editable:
                raise ValidationError('Показник не можна змінити', (FieldProblem(key, 'Недоступне або порожнє значення'),))
            changes.setdefault((reading.stream_id, reading.episode_id), []).append(ChannelValue(reading.channel_id, value))
        self.selection.amend_month(retained, tuple(
            HouseholdStreamInput(stream, episode or "", tuple(values), fresh.period)
            for (stream, episode), values in changes.items()
        ))
        return MutationResult('Показники виправлено', frozenset({
            RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS,
            RefreshTarget.ACCOUNTS, RefreshTarget.METERS,
        }))

    def _submit_period(self, command):
        from application.household_storage import HouseholdStreamInput
        from core.households import HouseholdError
        from core.metering import ChannelValue

        self.selection.require_context(command.context)
        if not command.expected_metering_context or len(command.expected_metering_context) != 1:
            raise HouseholdError('Missing retained month editor')
        retained = command.expected_metering_context[0]
        if retained.context != command.context or retained.editor.month != command.period:
            raise HouseholdError('Foreign month editor')
        fresh = self.period_form(command.period, installation_labels=True, amend=retained.amend)
        if fresh.mode != command.mode or fresh.expected_metering_context != command.expected_metering_context:
            raise ConflictError('Стан місяця змінився; відкрийте форму знову')
        if fresh.mode is PeriodFormMode.AMEND:
            return self._submit_amendment(retained, fresh, command.values)
        fields = {f.key: f for g in fresh.groups for f in g.fields}
        names = self._field_names(fresh)
        if set(command.values) - fields.keys():
            raise ValidationError('Невідомі поля місяця')
        values = {}
        for key, raw in command.values.items():
            if not raw.strip():
                continue
            if not fields[key].editable:
                message = 'Поле недоступне для подання'
                raise ValidationError(message, (FieldProblem(key, message),))
            values[key] = parse_decimal(raw, key, names[key])

        submitted = {}
        for stream, endpoint in retained.editor.pending_readings:
            key = self._pending_field_key(stream, endpoint)
            if endpoint.kind == 'current_month' and key in values:
                submitted.setdefault((stream, endpoint.episode_id), []).append(
                    ChannelValue(endpoint.channel_id, values[key]),
                )
        endpoints = tuple(
            HouseholdStreamInput(stream, episode_id, tuple(readings), fresh.period)
            for (stream, episode_id), readings in submitted.items()
        )
        inputs = tuple(
            UtilityPeriodInput(service.service.service_id, billed=AmountUpdate(values[key]))
            for service in retained.editor.services
            if (key := f'{service.service.service_id}.billed') in values
        )
        if not endpoints and not inputs and not fresh.can_save_without_values:
            raise ValidationError('Введіть хоча б один доступний показник або суму')
        saved = self.selection.submit_month(retained, inputs, endpoints)
        notice = 'Частину даних місяця збережено' if saved.partial else 'Місяць збережено повністю'
        return MutationResult(notice, frozenset({
            RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS,
            RefreshTarget.ACCOUNTS, RefreshTarget.METERS,
        }))
