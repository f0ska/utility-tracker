"""Compatibility facade for framework-neutral desktop workflows."""
from collections.abc import Callable
from dataclasses import replace

from application.desktop_billing_workflow import (
    DesktopBillingWorkflow,
    DesktopHouseholdBillingWorkflow,
    HouseholdDesktopBilling,
    _household_financial_call,
)
from application.desktop_contract import *  # Re-export the established desktop API.
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from application.desktop_metering_contract import (
    HouseholdMeteringScreen,
    MeteringBindingForm,
    MeteringScreen,
    MeterPreparation,
    SubmitMeteringBinding,
    SubmitMeteringPreparation,
)
from application.desktop_metering_workflow import (
    DesktopHouseholdMeteringProjection,
    DesktopMeteringWorkflow,
)
from application.desktop_period_workflow import (
    DesktopHouseholdPeriodWorkflow,
    DesktopPeriodWorkflow,
)
from application.desktop_read_workflow import DesktopReadWorkflow
from application.desktop_settings_workflow import (
    DesktopHouseholdSettingsWorkflow,
    DesktopSettingsWorkflow,
)
from core.settlement import AccountSettlement


class DesktopWorkflow:
    """Single application seam that wires independent desktop workflows."""

    def __init__(
        self, period_reader, period_editor, period_workflow,
        tariff_settings, tariff_workflow, quantity_defaults, accounts,
        account_ledger, export_builder, clock, metering: DesktopMeteringWorkflow | None = None,
        household: DesktopHouseholdWorkflow | None = None, household_finance: DesktopHouseholdBillingWorkflow | None = None, household_settings: DesktopHouseholdSettingsWorkflow | None = None, household_reader_factory: Callable[[str], object] | None = None, household_ledger_factory: Callable[[str], object] | None = None,
    ):
        self._metering = metering
        self._period = DesktopPeriodWorkflow(period_editor, period_workflow, clock)
        self._billing = DesktopBillingWorkflow(
            period_reader, period_workflow, accounts, account_ledger, clock,
        )
        self._settings = DesktopSettingsWorkflow(
            tariff_settings, tariff_workflow, quantity_defaults, accounts, clock,
        )
        self._read_workflow = DesktopReadWorkflow(
            period_reader, account_ledger, export_builder, clock,
        )

        self.household = household
        self.household_finance = household_finance
        self.household_settings = household_settings
        self._household_reader_factory = household_reader_factory
        self._household_ledger_factory = household_ledger_factory
        self._clock = clock
        self._export_builder = export_builder
        self._legacy_workflows = (self._period, self._billing, self._settings, self._read_workflow)
        self._activate_workspace()

    @property
    def context(self):
        return self._households().context if self.household is not None else None

    def validate_context(self, context) -> None:
        if context != self.context:
            raise ConflictError('Робочий простір змінився; відкрийте форму знову')

    def _households(self) -> DesktopHouseholdWorkflow:
        if self.household is None:
            raise ValidationError('Оселі недоступні')
        return self.household

    def _finance(self) -> DesktopHouseholdBillingWorkflow:
        if self.household_finance is None:
            raise ValidationError('Розрахунки оселі недоступні')
        return self.household_finance

    def _household_settings(self) -> DesktopHouseholdSettingsWorkflow:
        if self.household_settings is None:
            raise ValidationError('Налаштування оселі недоступні')
        return self.household_settings

    def _check_command(self, command):
        if self.household is None:
            return
        if command.context != self.context:
            raise ConflictError('Робочий простір змінився; відкрийте форму знову')

    def _form_context(self, form):
        return replace(form, context=self.context) if self.household is not None else form

    def select_household(self, household_id):
        context = self._households().select_household(household_id)
        self._invalidate_confirmations()
        self._activate_workspace()
        return context

    def select_legacy(self):
        context = self._households().select_legacy()
        self._invalidate_confirmations()
        self._activate_workspace()
        return context

    def _invalidate_confirmations(self):
        self._legacy_workflows[2].invalidate_confirmations()
        self._household_settings().invalidate_confirmations()

    def _legacy_settings_only(self):
        if self.context is not None and self.context.workspace_kind == 'household':
            raise ConflictError('Відкрийте налаштування оселі: Рахунки, Тарифи або параметри послуги')

    def _activate_workspace(self):
        if self.household is None or self.household.context.workspace_kind == 'legacy':
            if hasattr(self, '_legacy_workflows'):
                self._period, self._billing, self._settings, self._read_workflow = self._legacy_workflows
                self._read_workflow.context = self.context
            return
        household_id = self._households().require_context(self._households().context)
        assert self._household_reader_factory is not None and self._household_ledger_factory is not None
        reader = self._household_reader_factory(household_id)
        ledger = self._household_ledger_factory(household_id)
        self._period = DesktopHouseholdPeriodWorkflow(self.household, self._clock)
        self._billing = HouseholdDesktopBilling(self.household, self.household_finance, reader, ledger, self._clock)
        self._read_workflow = DesktopReadWorkflow(reader, ledger, self._export_builder, self._clock, self.context)

    def _billing_call(self, method, *args):
        def operation():
            return getattr(self._billing, method)(*args)
        if isinstance(self._billing, HouseholdDesktopBilling):
            return _household_financial_call(operation)
        return operation()

    def history_reversal_form(self, context, account_id, kind, fact_id):
        return self._finance().history_reversal_form(context, account_id, kind, fact_id)

    def financial_form(self, month, *, account_id=None, service_id=None):
        return self._finance().financial_form(month, account_id=account_id, service_id=service_id)

    def submit_financial(self, command):
        return self._finance().submit_financial(command)

    def execute_action(self, command):
        self._check_command(command)
        if command.action is ActionKey.SKIP:
            return self._billing_call('skip_payment', command.period, command.service_key)
        if command.action is ActionKey.CANCEL_SKIP:
            return self._billing_call('cancel_skip', command.period, command.service_key)
        raise ValidationError('Для цієї дії відкрийте форму')

    def account_settlement(self, account_key: str) -> AccountSettlement:
        return self._billing_call('account_settlement', account_key)

    def balance_adjustment_form(
        self,
        account_key: str,
    ) -> BalanceAdjustmentForm:
        return self._form_context(self._billing_call('balance_adjustment_form', account_key))

    def submit_balance_adjustment(
        self,
        command: SubmitBalanceAdjustment,
    ) -> MutationResult:
        self._check_command(command)
        return self._billing_call('submit_balance_adjustment', command)

    def cancel_balance_adjustment(
        self,
        command: SubmitBalanceAdjustmentCancellation,
    ) -> MutationResult:
        self._check_command(command)
        return self._billing_call('cancel_balance_adjustment', command)

    def period_form(self, period: str | None = None) -> PeriodForm:
        return self._form_context(self._period.period_form(period))

    def submit_period(self, command: SubmitPeriod) -> MutationResult:
        self._check_command(command)
        return self._period.submit_period(command)

    def cancel_confirmation(self, token: str) -> None:
        self._legacy_settings_only()
        return self._settings.cancel_confirmation(token)

    def billed_form(self, period: str, service_key: str) -> BilledForm:
        return self._form_context(self._billing_call('billed_form', period, service_key))

    def submit_billed(self, command: SubmitBilled) -> MutationResult:
        self._check_command(command)
        return self._billing_call('submit_billed', command)

    def payment_form(self, period: str, service_key: str) -> PaymentForm:
        return self._form_context(self._billing_call('payment_form', period, service_key))

    def submit_payment(self, command: SubmitPayment) -> MutationResult:
        self._check_command(command)
        return self._billing_call('submit_payment', command)

    def payment_cancellation_form(
        self,
        period: str,
        service_key: str,
    ) -> PaymentCancellationForm:
        return self._form_context(self._billing_call('payment_cancellation_form', period, service_key))

    def cancel_payment(
        self,
        command: SubmitPaymentCancellation,
    ) -> MutationResult:
        self._check_command(command)
        return self._billing_call('cancel_payment', command)

    def skip_payment(self, period: str, service_key: str, context=None) -> MutationResult:
        if self.household is not None and context != self.context and not (context is None and self.household.context.workspace_kind == 'legacy' and self.household.context.selection_generation == 0):
            raise ConflictError('Відкрийте дію знову')
        return self._billing_call('skip_payment', period, service_key)

    def cancel_skip(self, period: str, service_key: str, context=None) -> MutationResult:
        if self.household is not None and context != self.context and not (context is None and self.household.context.workspace_kind == 'legacy' and self.household.context.selection_generation == 0):
            raise ConflictError('Відкрийте дію знову')
        return self._billing_call('cancel_skip', period, service_key)

    def tariff_form(
        self, effective_date: str | None = None, account_key: str | None = None,
    ) -> TariffForm:
        self._legacy_settings_only()
        return self._form_context(self._settings.tariff_form(effective_date, account_key))

    def submit_tariffs(
        self,
        command: SubmitTariffs | LegacySubmitTariffs,
    ) -> MutationResult | RecalculationRequest:
        self._legacy_settings_only()
        self._check_command(command)
        return self._settings.submit_tariffs(command)

    def quantity_defaults_form(self) -> QuantityDefaultsForm:
        self._legacy_settings_only()
        return self._form_context(self._settings.quantity_defaults_form())

    def submit_quantity_defaults(
        self, command: SubmitQuantityDefaults,
    ) -> MutationResult:
        self._legacy_settings_only()
        self._check_command(command)
        return self._settings.submit_quantity_defaults(command)

    def resolve_tariff_recalculation(
        self,
        token: str,
        recalculate: bool,
    ) -> MutationResult:
        self._legacy_settings_only()
        return self._settings.resolve_tariff_recalculation(token, recalculate)

    def account_form(self) -> AccountForm:
        self._legacy_settings_only()
        return self._form_context(self._settings.account_form())

    def submit_accounts(self, command: SubmitAccounts) -> MutationResult:
        self._legacy_settings_only()
        self._check_command(command)
        return self._settings.submit_accounts(command)

    def dashboard(self) -> DashboardScreen:
        screen = self._form_context(self._read_workflow.dashboard())
        if screen.context is not None and screen.context.household_id is not None:
            screen = replace(screen, provider_notices=self.provider_availability_notices(screen.context.household_id))
        return screen

    def history(self, filters: HistoryFilter | None = None) -> HistoryScreen:
        return self._form_context(self._read_workflow.history(filters))

    def details(self, period: str) -> DetailsScreen:
        return self._form_context(self._read_workflow.details(period))

    def quick_report(self, period: str) -> QuickReportScreen:
        return self._form_context(self._read_workflow.quick_report(period))

    def export_form(self) -> ExportForm:
        return self._form_context(self._read_workflow.export_form())

    def build_export(self, command: SubmitExport) -> ExportArtifact:
        self._check_command(command)
        return self._read_workflow.build_export(command)

    def _legacy_metering_only(self):
        if self.context is not None and self.context.workspace_kind == 'household':
            raise ConflictError('Відкрийте Лічильники, Послуги або Рахунки обраної оселі')

    def _check_legacy_creation(self, context):
        if self.household is not None and context != self.context and not (context is None and self.household.context.selection_generation == 0):
            raise ConflictError('Робочий простір змінився; відкрийте форму знову')

    def _meters(self) -> DesktopMeteringWorkflow:
        if self._metering is None:
            raise ValidationError('Керування лічильниками недоступне')
        return self._metering

    def metering_screen(self, household_id: str | None = None) -> MeteringScreen | HouseholdMeteringScreen:
        if self.context is not None and self.context.workspace_kind == 'household':
            return DesktopHouseholdMeteringProjection(self._households()).screen(household_id)
        return self._form_context(self._meters().metering_screen(household_id))

    def create_metering_household(self, name: str, address: str = '', context=None) -> MutationResult:
        self._legacy_metering_only()
        self._check_legacy_creation(context)
        return self._meters().create_metering_household(name, address)

    def create_metering_supplier(self, name: str, context=None) -> MutationResult:
        self._legacy_metering_only()
        self._check_legacy_creation(context)
        return self._meters().create_metering_supplier(name)

    def create_metering_account(self, household_id: str, supplier_id: str, account_number: str, context=None) -> MutationResult:
        self._legacy_metering_only()
        self._check_legacy_creation(context)
        return self._meters().create_metering_account(household_id, supplier_id, account_number)

    def create_metering_stream(self, household_id: str, service_key: str, context=None) -> MutationResult:
        self._legacy_metering_only()
        self._check_legacy_creation(context)
        return self._meters().create_metering_stream(household_id, service_key)

    def metering_binding_form(self, household_id: str, service_key: str) -> MeteringBindingForm:
        self._legacy_metering_only()
        return self._form_context(self._meters().metering_binding_form(household_id, service_key))

    def submit_metering_binding(self, command: SubmitMeteringBinding) -> MutationResult:
        self._legacy_metering_only()
        self._check_command(command.form)
        return self._meters().submit_metering_binding(command)

    def prepare_adoption(self, household_id: str, stream_id: str, meter_present: bool) -> MeterPreparation:
        self._legacy_metering_only()
        return self._form_context(self._meters().prepare_adoption(household_id, stream_id, meter_present))

    def prepare_operation(self, household_id: str, stream_id: str, action: str) -> MeterPreparation:
        self._legacy_metering_only()
        return self._form_context(self._meters().prepare_operation(household_id, stream_id, action))

    def submit_metering_preparation(self, command: SubmitMeteringPreparation) -> MutationResult:
        self._legacy_metering_only()
        self._check_command(command.form)
        return self._meters().submit_metering_preparation(command)

    def create_service_tariff_plan(self, *args, **kwargs):
        return self._households().create_service_tariff_plan(*args, **kwargs)

    def list_service_tariff_plans(self, *args, **kwargs):
        return self._households().list_service_tariff_plans(*args, **kwargs)

    def list_catalog_services(self, *args, **kwargs):
        return self._households().list_catalog_services(*args, **kwargs)

    def prepare_catalog_service(self, *args, **kwargs):
        return self._households().prepare_catalog_service(*args, **kwargs)

    def commit_catalog_service(self, *args, **kwargs):
        return self._households().commit_catalog_service(*args, **kwargs)

    def save_catalog_service_with_providers(self, command, existing_provider_ids, new_provider_names):
        return self._households().save_catalog_service_with_providers(command, existing_provider_ids, new_provider_names)

    def list_provider_services(self, *args, **kwargs):
        return self._households().list_provider_services(*args, **kwargs)

    def list_provider_cutoffs(self, *args, **kwargs):
        return self._households().list_provider_cutoffs(*args, **kwargs)

    def prepare_provider_cutoff(self, *args, **kwargs):
        return self._households().prepare_provider_cutoff(*args, **kwargs)

    def commit_provider_cutoff(self, *args, **kwargs):
        return self._households().commit_provider_cutoff(*args, **kwargs)

    def list_available_provider_services(self, *args, **kwargs):
        return self._households().list_available_provider_services(*args, **kwargs)

    def provider_availability_notices(self, *args, **kwargs):
        return self._households().provider_availability_notices(*args, **kwargs)

    def prepare_provider_service(self, *args, **kwargs):
        return self._households().prepare_provider_service(*args, **kwargs)

    def commit_provider_service(self, *args, **kwargs):
        return self._households().commit_provider_service(*args, **kwargs)

    def prepare_service(self, *args, **kwargs):
        return self._households().prepare_service(*args, **kwargs)

    def commit_service(self, *args, **kwargs):
        return self._households().commit_service(*args, **kwargs)

    def list_service_types(self):
        return self._households().list_service_types()

    def list_provider_offerings(self, provider_id=None, service_type_id=None):
        return self._households().list_provider_offerings(provider_id, service_type_id)

    def list_utility_plans(self, offering_id=None):
        return self._households().list_utility_plans(offering_id)

    def create_provider(self, name):
        return self._households().create_provider(name)

    def utility_form(self, command):
        return self._households().utility_form(command)

    def submit_utility(self, form):
        return self._households().submit_utility(form)

    def catalogue_form(self, command):
        return self._households().catalogue_form(command)

    def submit_catalogue(self, form):
        return self._households().submit_catalogue(form)

    def enter_household_management(self):
        context = self._households().enter_household_management()
        self._invalidate_confirmations()
        self._activate_workspace()
        return context

    def list_household_management(self):
        return self._households().list_household_management()

    def archive_household(self, context, household_id):
        self._households().archive_household(context, household_id)
        self._invalidate_confirmations()
        self._activate_workspace()

    def validate_archive_final_reading(self, context, pending):
        self.validate_context(context)
        self._households().validate_archive_final_reading(context, pending)

    def restore_household(self, context, household_id):
        self._households().restore_household(context, household_id)
        self._invalidate_confirmations()

    def delete_household(self, context, household_id, *, confirmed):
        self._households().delete_household(context, household_id, confirmed=confirmed)
        self._invalidate_confirmations()
        self._activate_workspace()

    def list_households(self):
        return self._households().list_households()

    def create_household(self, context, name, address=None):
        return self._households().create_household(context, name, address)

    def list_suppliers(self):
        return self._households().list_suppliers()

    def create_supplier(self, context, name):
        return self._households().create_supplier(context, name)

    def list_supplier_accounts(self):
        return self._households().list_supplier_accounts()

    def create_supplier_account(self, context, supplier_id, account_number):
        return self._households().create_supplier_account(context, supplier_id, account_number)

    def list_accounts(self):
        return self._households().list_accounts()

    def create_account(self, context, title, supplier_account_id=None):
        return self._households().create_account(context, title, supplier_account_id)

    def list_plans(self):
        return self._households().list_plans()

    def create_plan(self, context, preset_key, name, supplier_id=None, rates=None):
        return self._households().create_plan(context, preset_key, name, supplier_id, rates)

    def list_services(self):
        return self._households().list_services()

    def create_service(self, context, preset_key, title, effective_month, account_id, plan_id, *, submission_supplier_account_id=None, bindings=(), sort_order=0):
        return self._households().create_service(context, preset_key, title, effective_month, account_id, plan_id, submission_supplier_account_id=submission_supplier_account_id, bindings=bindings, sort_order=sort_order)

    def service_histories(self, service_id):
        return self._households().service_histories(service_id)

    def resolve_service(self, service_id, month):
        return self._households().resolve_service(service_id, month)

    def replace_service_bindings(self, context, service_id, bindings, *, expected_revision):
        return self._households().replace_service_bindings(context, service_id, bindings, expected_revision=expected_revision)

    def list_meters(self):
        return self._households().list_meters()

    def meter_creation_form(self, service_type_id, name, channels):
        return self._households().meter_creation_form(service_type_id, name, channels)

    def submit_meter_creation(self, form):
        return self._households().submit_meter_creation(form)

    def list_streams(self):
        return self._households().list_streams()

    def create_stream(self, context, channels):
        return self._households().create_stream(context, channels)

    def create_named_meter(self, context, name, channels):
        return self._households().create_named_meter(context, name, channels)

    def assignment_form(self, service_id, month):
        return self._households().assignment_form(service_id, month)

    def submit_assignment(self, form):
        return self._households().submit_assignment(form)

    def activity_form(self, service_id, month, *, active):
        return self._households().activity_form(service_id, month, active=active)

    def disconnection_form(self, service_id, final_month):
        return self._households().disconnection_form(service_id, final_month)

    def submit_activity(self, form):
        return self._households().submit_activity(form)

    def resume_form(self, service_id, month):
        return self._households().resume_form(service_id, month)

    def submit_resume(self, form, openings):
        return self._households().submit_resume(form, openings)

    def meter_form(self, stream_id, action):
        return self._households().meter_form(stream_id, action)

    def submit_meter(self, form, values):
        return self._households().submit_meter(form, values)

    def plan_form(self, plan_id):
        return self._household_settings().plan_form(plan_id)

    def preview_plan(self, form, edits):
        return self._household_settings().preview_plan(form, edits)

    def confirm_plan(self, preview, correct_all=False):
        return self._household_settings().confirm_plan(preview, correct_all)

    def cancel_plan(self, preview):
        return self._household_settings().cancel_plan(preview)

    def copy_plan(self, form, name):
        return self._household_settings().copy_plan(form, name)

    def defaults_form(self, service_id):
        return self._household_settings().defaults_form(service_id)

    def submit_defaults(self, form, values):
        return self._household_settings().submit_defaults(form, values)

    def account_payments(self, context, account_id):
        return self._finance().account_payments(context, account_id)

    def account_adjustments(self, context, account_id):
        return self._finance().account_adjustments(context, account_id)
