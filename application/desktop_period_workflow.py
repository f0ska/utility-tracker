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
