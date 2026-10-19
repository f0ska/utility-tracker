from application.desktop_contract import (
    ConflictError,
    DecimalField,
    FieldProblem,
    MutationResult,
    NotFoundError,
    PeriodForm,
    PeriodFormMode,
    RefreshTarget,
    UtilityFieldGroup,
    ValidationError,
)
from application.desktop_support import parse_decimal, previous_period
from core.metering import MeteringError
from core.period_workflow import (
    NamedValue,
    PeriodCalculationError,
    UtilityPeriodInput,
)
from core.services import BillingMode


class DesktopPeriodWorkflow:
    """Period-input form construction and submission."""

    def __init__(self, period_editor, period_workflow, clock):
        self._period_editor = period_editor
        self._period_workflow = period_workflow
        self._clock = clock

    def period_form(self, period=None):
        mode = PeriodFormMode.AMEND if period else PeriodFormMode.CREATE
        period = period or previous_period(self._clock())
        projection = self._period_editor.load(period)
        groups = []
        for utility in projection.utilities:
            if utility.billing_mode is BillingMode.BILLED_ONLY:
                continue
            if mode is PeriodFormMode.AMEND and not utility.exists_in_period:
                continue
            fields = tuple(
                DecimalField(
                    f"{utility.service_key}.reading.{field.key}",
                    field.title, field.unit, field.value,
                    field.required, field.editable, field.lock_reason,
                )
                for field in utility.readings
            ) + tuple(
                DecimalField(
                    f"{utility.service_key}.quantity.{field.key}",
                    field.title, field.unit,
                    field.value if field.value is not None else field.default,
                    field.required, field.editable, field.lock_reason,
                )
                for field in utility.quantities
            )
            if fields or utility.episode_accounting:
                groups.append(UtilityFieldGroup(
                    utility.service_key, utility.title, fields, utility.can_edit,
                    ("Поточні показники лічильника не потрібні. Нарахування постачальника та оплата доступні."
                     if utility.episode_accounting and not utility.readings else None),
                ))
        return PeriodForm(period, mode, tuple(groups), projection.expected_metering_context)

    def submit_period(self, command):
        form = self.period_form(
            command.period if command.mode is PeriodFormMode.AMEND else None
        )
        if form.expected_metering_context != command.expected_metering_context:
            raise ConflictError('Стан лічильників змінився; відкрийте форму знову')
        if form.period != command.period:
            raise ValidationError("Період не відповідає поточній формі")
        known = {field.key for group in form.groups for field in group.fields}
        unknown = set(command.values) - known
        if unknown:
            raise ValidationError(f"Невідомі поля форми: {', '.join(sorted(unknown))}")
        utilities = []
        for group in form.groups:
            reading_fields = tuple(
                field for field in group.fields
                if field.editable and ".reading." in field.key
            )
            populated_readings = tuple(
                field for field in reading_fields
                if command.values.get(field.key, "").strip()
            )
            if populated_readings and len(populated_readings) != len(reading_fields):
                missing = tuple(
                    FieldProblem(field.key, "Заповніть усі показники лічильника")
                    for field in reading_fields
                    if not command.values.get(field.key, "").strip()
                )
                raise ValidationError(
                    "Показники багатозонного лічильника мають бути повними", missing,
                )
            readings = []
            quantities = []
            for field in group.fields:
                if not field.editable:
                    if field.key in command.values:
                        submitted = parse_decimal(command.values[field.key], field.key)
                        if submitted != field.initial:
                            raise ValidationError(
                                "Поле недоступне для редагування",
                                (FieldProblem(
                                    field.key, field.lock_reason
                                    or "Поле недоступне для редагування",
                                ),),
                            )
                    continue
                raw = command.values.get(field.key, "")
                if field.required and ".quantity." in field.key and not raw.strip():
                    raise ValidationError(
                        "Заповніть усі обов’язкові поля",
                        (FieldProblem(field.key, "Обов’язкове поле"),),
                    )
                value = parse_decimal(raw, field.key)
                item = NamedValue(field.key.rsplit(".", 1)[-1], value)
                (readings if ".reading." in field.key else quantities).append(item)
            if readings or quantities or (not group.fields and form.expected_metering_context is not None):
                utilities.append(UtilityPeriodInput(
                    group.service_key, tuple(readings), tuple(quantities),
                ))
        try:
            if command.mode is PeriodFormMode.AMEND:
                self._period_workflow.amend_period_inputs(command.period, tuple(utilities))
            else:
                automatic_services = self._period_editor.load(command.period).utilities
                submitted_services = {utility.service_key for utility in utilities}
                utilities.extend(
                    UtilityPeriodInput(service.service_key)
                    for service in automatic_services
                    if (service.billing_mode is not BillingMode.METERED or service.episode_accounting)
                    and service.service_key not in submitted_services
                )
                self._period_workflow.save(command.period, tuple(utilities), expected_metering_context=command.expected_metering_context)
        except MeteringError as error:
            raise ValidationError("Показники лічильника некоректні або зменшуються") from error
        except PeriodCalculationError as error:
            if str(error) == "Complete current episode endpoints required":
                raise ValidationError("Заповніть усі поточні показники лічильника") from error
            if str(error).startswith("Unknown period:"):
                raise NotFoundError(f"Період {command.period} не знайдено") from error
            raise ConflictError("Не вдалося зберегти показники через конфлікт даних") from error
        return MutationResult(
            "Показники збережено",
            frozenset({RefreshTarget.METERS, RefreshTarget.DASHBOARD, RefreshTarget.HISTORY}),
        )


class DesktopHouseholdPeriodWorkflow:
    """Desktop fields retain the complete scoped editor, including stream state."""
    def __init__(self, selection, clock):
        self.selection = selection
        self.clock = clock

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

    def period_form(self, period=None):
        return self._domain_operation(self._period_form, period)

    def submit_period(self, command):
        return self._domain_operation(self._submit_period, command)

    def _period_form(self, period=None):
        from datetime import date, timedelta

        from core.metering import calculate_monthly_consumption

        retained = self.selection.month_form(period or previous_period(self.clock()))
        editor = retained.editor
        groups = []
        for snapshot in editor.streams:
            consumption = calculate_monthly_consumption(snapshot.stream, snapshot.episodes, editor.month)
            missing = {(m.month, m.channel_id) for m in consumption.missing_endpoints}
            previous = (date.fromisoformat(editor.month + '-01') - timedelta(days=1)).strftime('%Y-%m')
            fields = []
            for month in (previous, editor.month):
                for channel in snapshot.stream.channels:
                    if (month, channel.channel_id) in missing:
                        fields.append(DecimalField(f'stream.{snapshot.stream.stream_id}.{month}.{channel.channel_id}', f'{channel.role} ({month})', channel.unit, None, True, editor.period_revision is None))
            if fields:
                groups.append(UtilityFieldGroup(snapshot.stream.stream_id, 'Показники потоку', tuple(fields), editor.period_revision is None))
        quantities = {q.service_id: {v.key: v.value for v in q.values} for q in editor.quantity_values}
        for service in editor.services:
            fields = tuple(DecimalField(f'{service.service.service_id}.quantity.{c.key}', c.title, c.unit, quantities[service.service.service_id].get(c.key), True, editor.period_revision is None) for c in service.plan.components if c.kind.value == 'quantity')
            groups.append(UtilityFieldGroup(service.service.service_id, service.service.title, fields, editor.period_revision is None))
        return PeriodForm(editor.month, PeriodFormMode.CREATE if editor.period_revision is None else PeriodFormMode.AMEND, tuple(groups), (retained,), retained.context)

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
        fresh = self.period_form(command.period)
        if fresh.expected_metering_context != command.expected_metering_context:
            raise ConflictError('Стан місяця змінився; відкрийте форму знову')
        if retained.editor.period_revision is not None:
            raise HouseholdError('Saved month inputs are immutable')
        fields = {f.key: f for g in fresh.groups for f in g.fields}
        if set(command.values) - fields.keys():
            raise ValidationError('Невідомі поля місяця')
        values = {}
        for key, field in fields.items():
            value = parse_decimal(command.values.get(key, ''), key)
            if field.required and value is None:
                raise ValidationError('Заповніть усі обов’язкові поля', (FieldProblem(key, 'Обов’язкове поле'),))
            values[key] = value
        endpoints = []
        for snapshot in retained.editor.streams:
            stream = snapshot.stream.stream_id
            months = {key.split('.')[2] for key in fields if key.startswith(f'stream.{stream}.')}
            for month in months:
                episode = next((e for e in reversed(snapshot.episodes) if e.opening.month <= month and (e.closing is None or e.closing.month >= month)), None)
                if episode is None:
                    raise HouseholdError('Missing meter episode')
                endpoints.append(HouseholdStreamInput(stream, episode.episode_id, tuple(ChannelValue(c.channel_id, values[f'stream.{stream}.{month}.{c.channel_id}']) for c in snapshot.stream.channels), month))
        inputs = tuple(UtilityPeriodInput(s.service.service_id, quantities=tuple(NamedValue(c.key, values[f'{s.service.service_id}.quantity.{c.key}']) for c in s.plan.components if c.kind.value == 'quantity')) for s in retained.editor.services)
        self.selection.submit_month(retained, inputs, tuple(endpoints))
        return MutationResult('Місяць збережено', frozenset({RefreshTarget.DASHBOARD, RefreshTarget.HISTORY, RefreshTarget.DETAILS}))
