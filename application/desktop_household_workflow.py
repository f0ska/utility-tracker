"""Shared selection and retained configuration-form policy."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from typing import cast
from zoneinfo import ZoneInfo

from application.desktop_household_contract import (
    HouseholdActivityForm,
    HouseholdAssignmentForm,
    HouseholdMeterCreationForm,
    HouseholdMeterForm,
    HouseholdMonthForm,
    HouseholdResumeForm,
    HouseholdUtilityForm,
    UtilityCatalogueForm,
)
from application.household_storage import (
    HouseholdMeterConfiguration,
    HouseholdMeterCreation,
    HouseholdMeterStorage,
    HouseholdPeriodSnapshot,
    HouseholdPeriodStorage,
    HouseholdStorage,
    HouseholdStreamInput,
    NamedHouseholdMeterCreation,
    UtilityAgreementChange,
    UtilityAgreementSetup,
    UtilityCatalogueCommand,
)
from core.households import (
    HouseholdConflictError,
    HouseholdContext,
    HouseholdError,
    HouseholdService,
    next_month,
    validate_month,
)
from core.metering import ChannelValue, MeasurementChannel, MeasurementStream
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

    def select_legacy(self) -> HouseholdContext:
        context = HouseholdContext('legacy', None, self.context.selection_generation + 1)
        self.storage.save_workspace(context)
        self.context = context
        return self.context

    def require_context(self, context: HouseholdContext) -> str:
        if context != self.context:
            raise HouseholdConflictError('Workspace selection changed; reopen the form')
        if context.household_id is None:
            raise HouseholdError('Select a household')
        return context.household_id

    def _require_editable_month(self, month: str) -> None:
        year, number = map(int, validate_month(month).split('-'))
        current = self._clock()
        if (year, number) > (current.year, current.month):
            raise HouseholdError('Оберіть поточний або минулий звітний місяць.')

    def create_service_tariff_plan(self, *args, **kwargs):
        return self.storage.create_service_tariff_plan(*args, **kwargs)

    def list_service_tariff_plans(self, *args, **kwargs):
        return self.storage.list_service_tariff_plans(*args, **kwargs)

    def list_catalog_services(self, *args, **kwargs):
        return self.storage.list_catalog_services(*args, **kwargs)

    def prepare_catalog_service(self, *args, **kwargs):
        return self.storage.prepare_catalog_service(*args, **kwargs)

    def commit_catalog_service(self, *args, **kwargs):
        return self.storage.commit_catalog_service(*args, **kwargs)

    def save_catalog_service_with_providers(self, command, existing_provider_ids, new_provider_names):
        return self.storage.save_catalog_service_with_providers(command, existing_provider_ids, new_provider_names)

    def list_provider_services(self, *args, **kwargs):
        return self.storage.list_provider_services(*args, **kwargs)

    def list_provider_cutoffs(self, *args, **kwargs):
        return self.storage.list_provider_cutoffs(*args, **kwargs)

    def prepare_provider_cutoff(self, *args, **kwargs):
        return self.storage.prepare_provider_cutoff(*args, **kwargs)

    def commit_provider_cutoff(self, *args, **kwargs):
        return self.storage.commit_provider_cutoff(*args, **kwargs)

    def list_available_provider_services(self, *args, **kwargs):
        return self.storage.list_available_provider_services(*args, **kwargs)

    def provider_availability_notices(self, *args, **kwargs):
        return self.storage.provider_availability_notices(*args, **kwargs)

    def prepare_provider_service(self, *args, **kwargs):
        return self.storage.prepare_provider_service(*args, **kwargs)

    def commit_provider_service(self, *args, **kwargs):
        return self.storage.commit_provider_service(*args, **kwargs)

    def prepare_service(self, command):
        if command.household_id != self.require_context(self.context):
            raise HouseholdError('Foreign service command')
        self._require_editable_month(command.effective_month)
        return self.storage.prepare_service(command)

    def commit_service(self, expected):
        if expected.command.household_id != self.require_context(self.context):
            raise HouseholdError('Foreign service preparation')
        self._require_editable_month(expected.command.effective_month)
        return self.storage.commit_service(expected)

    def list_service_types(self):
        return self.storage.list_service_types()

    def list_provider_offerings(self, provider_id=None, service_type_id=None):
        return tuple(o for o in self.storage.list_provider_offerings()
                     if (provider_id is None or o.provider_id == provider_id)
                     and (service_type_id is None or o.service_type_id == service_type_id))

    def list_utility_plans(self, offering_id=None):
        return self.storage.list_utility_plans(offering_id)

    def create_provider(self, name):
        return self.storage.create_supplier(name)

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

    def catalogue_form(self, command: UtilityCatalogueCommand) -> UtilityCatalogueForm:
        return UtilityCatalogueForm(self.storage.prepare_catalogue(command))

    def submit_catalogue(self, form: UtilityCatalogueForm):
        return self.storage.commit_catalogue(form.preparation)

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


    def month_form(self, month: str) -> HouseholdMonthForm:
        household = self.require_context(self.context)
        if self.periods is None:
            raise HouseholdError('Household period storage is unavailable')
        return HouseholdMonthForm(self.context, self.periods.editor(household, month))

    def submit_month(self, form: HouseholdMonthForm, inputs: tuple[UtilityPeriodInput, ...], readings: tuple[HouseholdStreamInput, ...] = ()) -> HouseholdPeriodSnapshot:
        household = self.require_context(form.context)
        if household != form.editor.household_id:
            raise HouseholdError('Foreign period editor')
        if self.periods is None:
            raise HouseholdError('Household period storage is unavailable')
        return self.periods.save(form.editor, inputs, readings)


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
            self.context = HouseholdContext('legacy', None, self.context.selection_generation + 1)

    def create_household(self, context, name, address=None):
        self._check_context(context)
        return self.storage.create_household(name, address)

    def list_suppliers(self):
        return self.storage.list_suppliers()

    def create_supplier(self, context, name):
        self.require_context(context)
        return self.storage.create_supplier(name)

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
                           channels: tuple[MeasurementChannel, ...]) -> HouseholdMeterConfiguration:
        from uuid import uuid4

        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        command = NamedHouseholdMeterCreation(MeasurementStream(uuid4().hex, household, channels), name.strip())
        return self.meters.commit_named_creation(self.meters.prepare_named_creation(command))

    def create_stream(self, context, channels):
        from uuid import uuid4

        household = self.require_context(context)
        if self.meters is None:
            raise HouseholdError('Household meter storage is unavailable')
        return self.meters.create_stream(MeasurementStream(uuid4().hex, household, channels))
