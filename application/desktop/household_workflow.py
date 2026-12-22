"""Shared selection and retained configuration-form policy."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from zoneinfo import ZoneInfo

from application.desktop.contract import ValidationError
from application.desktop.household_contract import (
    AccountCorrectionForm,
    AccountReplacementPreview,
    HouseholdActivityForm,
    HouseholdAssignmentForm,
    HouseholdMeterCreationForm,
    HouseholdMeterForm,
    HouseholdMonthForm,
    HouseholdResumeForm,
    HouseholdTerminalForm,
    HouseholdUtilityForm,
)
from application.desktop.support import previous_period
from application.household_storage import (
    AccountCorrectionState,
    HouseholdMeterConfiguration,
    HouseholdMeterCreation,
    HouseholdMeterStorage,
    HouseholdPeriodSnapshot,
    HouseholdPeriodStorage,
    HouseholdStorage,
    HouseholdStreamInput,
    MeterBindingForm,
    MeterInstallation,
    MeterMetadata,
    NamedHouseholdMeterCreation,
    NewPaymentAccount,
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
    UtilityAgreementChange,
    UtilityAgreementSetup,
)
from core.households import (
    HouseholdAccount,
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
    next_month,
    validate_month,
)
from core.metering import ChannelValue, MeasurementStream
from core.metering_records import Household, StreamSnapshot
from core.period_workflow import UtilityPeriodInput


def kyiv_clock() -> datetime:
    return datetime.now(ZoneInfo("Europe/Kyiv"))


class DesktopHouseholdWorkflow:
    def __init__(self, storage: HouseholdStorage, periods: HouseholdPeriodStorage | None = None, meters: HouseholdMeterStorage | None = None, *, clock: Callable[[], date] = kyiv_clock):
        self.storage = storage
        self.periods = periods
        self.meters = meters
        self._clock = clock
        self.context = storage.workspace_context()

    def select_household(self, household_id: str) -> HouseholdContext:
        context = HouseholdContext('household', household_id, self.context.selection_generation + 1)
        self.storage.save_workspace(context)
        self.context = context
        return self.context

    def require_context(self, context: HouseholdContext) -> str:
        if context != self.context:
            raise HouseholdConflictError('Workspace selection changed; reopen the form')
        if context.household_id is None:
            raise HouseholdError('Select a household')
        return context.household_id

    def displaced_account_ids(self, context: HouseholdContext, service_id: str) -> tuple[str, ...]:
        return self.storage.displaced_account_ids(self.require_context(context), service_id)

    def account_correction_form(self, context: HouseholdContext, account_id: str) -> AccountCorrectionForm:
        household = self.require_context(context)
        state = self.storage.account_correction_state(household, account_id, self._clock().strftime("%Y-%m"))
        return AccountCorrectionForm(context, state.account, state.supplier_account, state.uses, state.active_uses)

    def submit_account_correction(self, form: AccountCorrectionForm, *, title: str, account_number: str | None) -> HouseholdAccount:
        self.require_context(form.context)
        state = AccountCorrectionState(form.account, form.supplier_account, form.uses, form.active_uses)
        return self.storage.correct_account(form.context, state, self._clock().strftime("%Y-%m"), title, account_number)

    def preview_account_replacement(self, context: HouseholdContext, service: HouseholdService, effective_month: str, target: HouseholdAccount | NewPaymentAccount) -> AccountReplacementPreview:
        household = self.require_context(context)
        state = self.storage.prepare_account_replacement(household, service, effective_month, target)
        return AccountReplacementPreview(context, service, effective_month, state.next_assignment_month, state.old_account, target, state)

    def confirm_account_replacement(self, preview: AccountReplacementPreview) -> HouseholdService:
        self.require_context(preview.context)
        if (preview.old_account, preview.next_assignment_month) != (preview._state.old_account, preview._state.next_assignment_month):
            raise HouseholdConflictError("Replacement preview changed")
        return self.storage.replace_payment_account(preview.context, preview.service, preview.effective_month, preview.target, preview._state)

    def _require_editable_month(self, month: str) -> None:
        year, number = map(int, validate_month(month).split('-'))
        current = self._clock()
        if (year, number) > (current.year, current.month):
            raise HouseholdError('Оберіть поточний або минулий звітний місяць.')

    def validate_service_edit(
        self, edit: ServiceSetup | ServiceChange | ServiceConfigurationPreparation,
    ) -> None:
        household_id = self.require_context(self.context)
        command = edit.command if isinstance(edit, ServiceConfigurationPreparation) else edit
        if command.installation_context is not None:
            self.require_context(command.installation_context)
        if command.household_id != household_id:
            if isinstance(edit, ServiceConfigurationPreparation):
                raise HouseholdError('Foreign service preparation')
            raise HouseholdError('Foreign service command')
        if not isinstance(command, ServiceChange) or command.dated_handoff is None:
            self._require_editable_month(command.effective_month)
        elif command.installation_context is None:
            raise HouseholdError('Відкрийте форму послуги знову')

    def utility_form(self, command: UtilityAgreementSetup | UtilityAgreementChange) -> HouseholdUtilityForm:
        if command.household_id != self.require_context(self.context):
            raise HouseholdError('Foreign utility command')
        self._require_editable_month(command.effective_month)
        return HouseholdUtilityForm(self.context, self.storage.prepare_utility(command))

    def submit_utility(self, form: HouseholdUtilityForm) -> HouseholdService:
        if form.preparation.command.household_id != self.require_context(form.context):
            raise HouseholdError('Foreign utility preparation')
        self._require_editable_month(form.preparation.command.effective_month)
        return self.storage.commit_utility(form.preparation)

    def assignment_form(self, service_id: str, month: str) -> HouseholdAssignmentForm:
        household_id = self.require_context(self.context)
        self._require_editable_month(month)
        resolved = self.storage.resolve_service(household_id, service_id, month)
        assignment = resolved.assignment
        return HouseholdAssignmentForm(self.context, service_id, month, resolved.service.revision, assignment.account_id, cast(str, assignment.plan_id), assignment.submission_supplier_account_id)

    def submit_assignment(self, form: HouseholdAssignmentForm) -> HouseholdService:
        household_id = self.require_context(form.context)
        self._require_editable_month(form.effective_month)
        return self.storage.assign_service(household_id, form.service_id, form.effective_month, form.account_id, form.plan_id, expected_revision=form.expected_revision, submission_supplier_account_id=form.submission_supplier_account_id)

    def activity_form(self, service_id: str, month: str, *, active: bool) -> HouseholdActivityForm:
        household_id = self.require_context(self.context)
        self._require_editable_month(month)
        resolved = self.storage.resolve_service(household_id, service_id, month)
        return HouseholdActivityForm(self.context, service_id, month, resolved.service.revision, active)

    def disconnection_form(self, service_id: str, final_month: str) -> HouseholdActivityForm:
        return self.activity_form(service_id, next_month(final_month), active=False)

    def submit_activity(self, form: HouseholdActivityForm) -> HouseholdService:
        household_id = self.require_context(form.context)
        self._require_editable_month(form.effective_month)
        if form.active and self.meters is not None:
            prepared = self.meters.prepare_resume(household_id, form.service_id, form.effective_month)
            if prepared.service_revision != form.expected_revision:
                raise HouseholdConflictError('Service revision changed')
            return self.meters.commit_resume(prepared, (), protect_saved_periods=True)
        return self.storage.set_activity(household_id, form.service_id, form.effective_month, form.active, expected_revision=form.expected_revision, protect_saved_periods=True)


    def terminal_form(self, service_id: str, closure_date: date, *, resource_stop: bool) -> HouseholdTerminalForm:
        household = self.require_context(self.context)
        if self.periods is None:
            raise HouseholdError('Облік оселі недоступний')
        return HouseholdTerminalForm(
            self.context, self.periods.prepare_terminal(household, service_id, closure_date, resource_stop=resource_stop),
        )

    def submit_terminal(self, form: HouseholdTerminalForm, readings: tuple[HouseholdStreamInput, ...]) -> None:
        household = self.require_context(form.context)
        if self.periods is None or household != form.preparation.household_id:
            raise HouseholdConflictError('Стан оселі змінився. Відкрийте форму знову')
        self.periods.commit_terminal(form.preparation, readings)

    def month_form(self, month: str, *, amend: bool = False) -> HouseholdMonthForm:
        household = self.require_context(self.context)
        if self.periods is None:
            raise HouseholdError('Household period storage is unavailable')
        editor = self.periods.reading_editor(household, month, amend=amend)
        if editor.period_revision is None and editor.unavailable_reason is None and month != previous_period(self._clock()):
            raise ValidationError('Показники можна подавати лише за попередній календарний місяць')
        return HouseholdMonthForm(self.context, editor, amend)

    def submit_month(self, form: HouseholdMonthForm, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot:
        household = self.require_context(form.context)
        if household != form.editor.household_id:
            raise HouseholdError('Foreign period editor')
        if self.periods is None:
            raise HouseholdError('Household period storage is unavailable')
        if form.editor.month != previous_period(self._clock()):
            raise ValidationError('Показники можна подавати лише за попередній календарний місяць')
        return self.periods.save(form.editor, inputs, readings)


    def amend_month(self, form: HouseholdMonthForm, readings: tuple[HouseholdStreamInput, ...]) -> HouseholdPeriodSnapshot:
        household = self.require_context(form.context)
        if self.periods is None or not form.amend or household != form.editor.household_id:
            raise HouseholdConflictError('Стан оселі змінився. Відкрийте форму знову')
        return self.periods.amend(form.editor, readings)

    def meter_form(self, stream_id: str, action: str) -> HouseholdMeterForm:
        household = self.require_context(self.context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        return HouseholdMeterForm(self.context, self.meters.prepare(household, stream_id, action))

    def submit_meter(self, form: HouseholdMeterForm, values: tuple[ChannelValue, ...]) -> StreamSnapshot:
        household = self.require_context(form.context)
        if household != form.preparation.household_id or self.meters is None:
            raise HouseholdError('Foreign or unavailable meter preparation')
        return self.meters.commit(form.preparation, values)

    def resume_form(self, service_id: str, month: str) -> HouseholdResumeForm:
        household = self.require_context(self.context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        self._require_editable_month(month)
        return HouseholdResumeForm(self.context, self.meters.prepare_resume(household, service_id, month))

    def submit_resume(self, form: HouseholdResumeForm, openings: tuple[tuple[str, tuple[ChannelValue, ...]], ...]) -> HouseholdService:
        household = self.require_context(form.context)
        if household != form.preparation.household_id or self.meters is None:
            raise HouseholdError('Foreign or unavailable resumption preparation')
        self._require_editable_month(form.preparation.month)
        return self.meters.commit_resume(form.preparation, openings, protect_saved_periods=True)


    def _check_context(self, context):
        if context != self.context:
            raise HouseholdConflictError('Workspace selection changed; reopen the form')

    def enter_household_management(self) -> HouseholdContext:
        self.context = replace(self.context, selection_generation=self.context.selection_generation + 1)
        return self.context

    def list_household_management(self):
        return self.storage.list_household_management()

    def list_households(self):
        return tuple(Household(row.household_id, row.name, row.address)
                     for row in self.list_household_management() if not row.archived)

    def archive_household(self, context, household_id):
        self._check_context(context)
        self.storage.archive_household(household_id)
        self._clear_unavailable_household(household_id)

    def validate_archive_final_reading(self, context, pending):
        self._check_context(context)
        self.storage.validate_archive_final_reading(pending)

    def restore_household(self, context, household_id):
        self._check_context(context)
        self.storage.restore_household(household_id)

    def delete_household(self, context, household_id, *, confirmed):
        self._check_context(context)
        if not confirmed:
            raise HouseholdError('Підтвердьте видалення оселі')
        self.storage.delete_household(household_id)
        self._clear_unavailable_household(household_id)

    def _clear_unavailable_household(self, household_id):
        if self.context.household_id == household_id:
            self.context = HouseholdContext('neutral', None, self.context.selection_generation + 1)

    def create_household(self, context, name, address=None):
        self._check_context(context)
        return self.storage.create_household(name, address)

    def list_supplier_accounts(self):
        return self.storage.list_supplier_accounts(self.require_context(self.context))

    def create_supplier_account(self, context, supplier_id, account_number):
        return self.storage.create_supplier_account(self.require_context(context), supplier_id, account_number)

    def list_accounts(self):
        return self.storage.list_accounts(self.require_context(self.context))

    def create_account(self, context, title, supplier_account_id=None):
        return self.storage.create_account(self.require_context(context), title, supplier_account_id)

    def list_plans(self):
        return self.storage.list_plans()

    def create_plan(self, context, preset_key, name, supplier_id=None, rates=None):
        self.require_context(context)
        return self.storage.create_plan(preset_key, name, supplier_id, rates)

    def list_services(self):
        return self.storage.list_services(self.require_context(self.context))

    def create_service(self, context, preset_key, title, effective_month, account_id, plan_id, *, submission_supplier_account_id=None, bindings=(), sort_order=0):
        household = self.require_context(context)
        self._require_editable_month(effective_month)
        return self.storage.create_service(household, preset_key, title, effective_month, account_id, plan_id, submission_supplier_account_id=submission_supplier_account_id, bindings=bindings, sort_order=sort_order, protect_saved_periods=True)

    def service_histories(self, service_id):
        return self.storage.histories(self.require_context(self.context), service_id)

    def resolve_service(self, service_id, month):
        return self.storage.resolve_service(self.require_context(self.context), service_id, month)

    def replace_service_bindings(self, context, service_id, bindings, *, expected_revision):
        return self.storage.replace_bindings(self.require_context(context), service_id, bindings, expected_revision=expected_revision)

    def service_meter_requirements_met(self, context: HouseholdContext, service_id: str, month: str) -> bool:
        household = self.require_context(context)
        return self.meters is not None and self.meters.service_meter_requirements_met(household, service_id, month)

    def meter_binding_form(self, context: HouseholdContext, service_id: str, month: str) -> MeterBindingForm:
        self.require_context(context)
        self._require_editable_month(month)
        if self.meters is None:
            raise HouseholdError('Сховище лічильників недоступне.')
        return self.meters.meter_binding_form(context, service_id, month)

    def submit_meter_bindings(self, form: MeterBindingForm, bindings: tuple[MeasurementBinding, ...]) -> HouseholdService:
        self.require_context(form.context)
        self._require_editable_month(form.month)
        if self.meters is None:
            raise HouseholdError('Сховище лічильників недоступне.')
        return self.meters.submit_meter_bindings(form, bindings)

    def meter_installations(self, context: HouseholdContext) -> tuple[MeterInstallation, ...]:
        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError("Сховище лічильників недоступне.")
        return self.meters.meter_installations(household)

    def add_meter_installation(self, context: HouseholdContext, month: str, catalog_service_id: str, zone_count: int, metadata: MeterMetadata, openings: tuple[Decimal, ...]) -> MeterInstallation:
        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError("Сховище лічильників недоступне.")
        self._require_editable_month(month)
        return self.meters.add_meter_installation(household, month, catalog_service_id, zone_count, metadata, openings)

    def edit_meter_installation(self, context: HouseholdContext, expected: MeterInstallation, metadata: MeterMetadata) -> MeterInstallation:
        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError("Сховище лічильників недоступне.")
        return self.meters.edit_meter_installation(household, expected, metadata)

    def remove_meter_installation(self, context: HouseholdContext, expected: MeterInstallation, month: str, finals: tuple[Decimal, ...], removed_on: date | None) -> MeterInstallation:
        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError("Сховище лічильників недоступне.")
        self._require_editable_month(month)
        return self.meters.remove_meter_installation(household, expected, month, finals, removed_on)

    def list_meters(self):
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        return self.meters.list_meters(self.require_context(self.context))

    def meter_creation_form(self, service_type_id, name, channels):
        from uuid import uuid4

        household = self.require_context(self.context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        command = HouseholdMeterCreation(MeasurementStream(uuid4().hex, household, channels), service_type_id, name)
        return HouseholdMeterCreationForm(self.context, self.meters.prepare_creation(command))

    def submit_meter_creation(self, form):
        household = self.require_context(form.context)
        if self.meters is None or form.preparation.command.stream.household_id != household:
            raise HouseholdError('Meter household changed')
        return self.meters.commit_creation(form.preparation)

    def list_streams(self):
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        return self.meters.list_streams(self.require_context(self.context))

    def create_named_meter(self, context: HouseholdContext, name: str,
                           catalog_service_id: str, zone_count: int) -> HouseholdMeterConfiguration:
        from uuid import uuid4

        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        from core.households import catalogue_registers

        channels = catalogue_registers(zone_count)
        command = NamedHouseholdMeterCreation(
            MeasurementStream(uuid4().hex, household, channels), name.strip(), catalog_service_id,
        )
        return self.meters.commit_named_creation(self.meters.prepare_named_creation(command))

    def create_stream(self, context, channels):
        from uuid import uuid4

        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        return self.meters.create_stream(MeasurementStream(uuid4().hex, household, channels))
