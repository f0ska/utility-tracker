"""Framework-neutral household desktop workflows."""
from collections.abc import Callable
from dataclasses import replace

from application.desktop_billing_workflow import (
    DesktopHouseholdBillingWorkflow,
    HouseholdDesktopBilling,
    _household_financial_call,
)
from application.desktop_contract import *  # Re-export the established desktop API.
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from application.desktop_metering_workflow import DesktopHouseholdMeteringProjection
from application.desktop_period_workflow import DesktopHouseholdPeriodWorkflow
from application.desktop_read_workflow import DesktopReadWorkflow
from application.desktop_settings_workflow import DesktopHouseholdSettingsWorkflow
from core.metering_records import Supplier
from core.settlement import AccountSettlement


class DesktopWorkflow:
    """Single application seam that wires independent desktop workflows."""

    def __init__(
        self, *, household: DesktopHouseholdWorkflow,
        household_finance: DesktopHouseholdBillingWorkflow,
        household_settings: DesktopHouseholdSettingsWorkflow,
        household_reader_factory: Callable[[str], object],
        household_ledger_factory: Callable[[str], object],
        export_builder, clock,
    ):
        self.household = household
        self.household_finance = household_finance
        self.household_settings = household_settings
        self._household_reader_factory = household_reader_factory
        self._household_ledger_factory = household_ledger_factory
        self._clock = clock
        self._export_builder = export_builder
        self._period = DesktopHouseholdPeriodWorkflow(household, clock)

    @property
    def context(self):
        return self.household.context

    def validate_context(self, context) -> None:
        if context != self.context:
            raise ConflictError('Робочий простір змінився; відкрийте форму знову')

    def _selected_household(self) -> str:
        if self.context.household_id is None:
            raise ValidationError('Оберіть оселю')
        return self.context.household_id

    def _check_command(self, command):
        self.validate_context(command.context)
        self._selected_household()

    def select_household(self, household_id):
        context = self.household.select_household(household_id)
        self.household_settings.invalidate_confirmations()
        return context

    def _read_workflow(self):
        household_id = self._selected_household()
        return DesktopReadWorkflow(
            self._household_reader_factory(household_id),
            self._household_ledger_factory(household_id),
            self._export_builder, self._clock, self.context,
        )

    def _billing_call(self, method, *args):
        household_id = self._selected_household()
        billing = HouseholdDesktopBilling(
            self.household, self.household_finance,
            self._household_reader_factory(household_id),
            self._household_ledger_factory(household_id), self._clock,
        )
        return _household_financial_call(lambda: getattr(billing, method)(*args))

    def history_reversal_form(self, context, account_id, kind, fact_id):
        return self.household_finance.history_reversal_form(context, account_id, kind, fact_id)

    def financial_form(self, month, *, account_id=None, service_id=None):
        return self.household_finance.financial_form(month, account_id=account_id, service_id=service_id)

    def submit_financial(self, command):
        return self.household_finance.submit_financial(command)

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
        return self._billing_call('balance_adjustment_form', account_key)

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
        self._selected_household()
        return self._period.period_form(period)

    def submit_period(self, command: SubmitPeriod) -> MutationResult:
        self._check_command(command)
        return self._period.submit_period(command)

    def billed_form(self, period: str, service_key: str) -> BilledForm:
        return self._billing_call('billed_form', period, service_key)

    def submit_billed(self, command: SubmitBilled) -> MutationResult:
        self._check_command(command)
        return self._billing_call('submit_billed', command)

    def payment_form(self, period: str, service_key: str) -> PaymentForm:
        return self._billing_call('payment_form', period, service_key)

    def submit_payment(self, command: SubmitPayment) -> MutationResult:
        self._check_command(command)
        return self._billing_call('submit_payment', command)

    def payment_cancellation_form(
        self,
        period: str,
        service_key: str,
    ) -> PaymentCancellationForm:
        return self._billing_call('payment_cancellation_form', period, service_key)

    def cancel_payment(
        self,
        command: SubmitPaymentCancellation,
    ) -> MutationResult:
        self._check_command(command)
        return self._billing_call('cancel_payment', command)

    def skip_payment(self, period: str, service_key: str, context=None) -> MutationResult:
        self.validate_context(context)
        return self._billing_call('skip_payment', period, service_key)

    def cancel_skip(self, period: str, service_key: str, context=None) -> MutationResult:
        self.validate_context(context)
        return self._billing_call('cancel_skip', period, service_key)

    def dashboard(self) -> DashboardScreen:
        if self.context.household_id is None:
            message = 'Оберіть оселю' if self.list_households() else 'Створіть оселю'
            return DashboardScreen(
                self._clock().strftime('%Y-%m'), message, (), (), False, False,
                None, 'one_per_service', 'Обрано до оплати', self.context,
            )
        screen = self._read_workflow().dashboard()
        if screen.context is not None and screen.context.household_id is not None:
            screen = replace(screen, provider_notices=self.provider_availability_notices(screen.context.household_id))
        return screen

    def history(self, filters: HistoryFilter | None = None) -> HistoryScreen:
        return self._read_workflow().history(filters)

    def details(self, period: str) -> DetailsScreen:
        return self._read_workflow().details(period)

    def quick_report(self, period: str) -> QuickReportScreen:
        return self._read_workflow().quick_report(period)

    def export_form(self) -> ExportForm:
        return self._read_workflow().export_form()

    def build_export(self, command: SubmitExport) -> ExportArtifact:
        self._check_command(command)
        return self._read_workflow().build_export(command)

    def metering_screen(self, household_id: str | None = None):
        self._selected_household()
        return DesktopHouseholdMeteringProjection(self.household).screen(household_id)

    def create_service_tariff_plan(self, *args, **kwargs):
        return self.household.create_service_tariff_plan(*args, **kwargs)

    def list_service_tariff_plans(self, *args, **kwargs):
        return self.household.list_service_tariff_plans(*args, **kwargs)

    def list_catalog_services(self, *args, **kwargs):
        return self.household.list_catalog_services(*args, **kwargs)

    def prepare_catalog_service(self, *args, **kwargs):
        return self.household.prepare_catalog_service(*args, **kwargs)

    def commit_catalog_service(self, *args, **kwargs):
        return self.household.commit_catalog_service(*args, **kwargs)

    def save_catalog_service_with_providers(self, command, existing_provider_ids, new_provider_names):
        return self.household.save_catalog_service_with_providers(command, existing_provider_ids, new_provider_names)

    def list_provider_services(self, *args, **kwargs):
        return self.household.list_provider_services(*args, **kwargs)

    def list_provider_cutoffs(self, *args, **kwargs):
        return self.household.list_provider_cutoffs(*args, **kwargs)

    def prepare_provider_cutoff(self, *args, **kwargs):
        return self.household.prepare_provider_cutoff(*args, **kwargs)

    def commit_provider_cutoff(self, *args, **kwargs):
        return self.household.commit_provider_cutoff(*args, **kwargs)

    def list_available_provider_services(self, *args, **kwargs):
        return self.household.list_available_provider_services(*args, **kwargs)

    def provider_availability_notices(self, *args, **kwargs):
        return self.household.provider_availability_notices(*args, **kwargs)

    def prepare_provider_service(self, *args, **kwargs):
        return self.household.prepare_provider_service(*args, **kwargs)

    def commit_provider_service(self, *args, **kwargs):
        return self.household.commit_provider_service(*args, **kwargs)

    def prepare_service(self, *args, **kwargs):
        return self.household.prepare_service(*args, **kwargs)

    def commit_service(self, *args, **kwargs):
        return self.household.commit_service(*args, **kwargs)

    def list_service_types(self):
        return self.household.list_service_types()

    def list_provider_offerings(self, provider_id=None, service_type_id=None):
        return self.household.list_provider_offerings(provider_id, service_type_id)

    def list_utility_plans(self, offering_id=None):
        return self.household.list_utility_plans(offering_id)

    def create_provider(self, name):
        return self.household.create_provider(name)

    def rename_provider(self, provider_id: str, expected_name: str, name: str) -> Supplier:
        return self.household.rename_provider(provider_id, expected_name, name)

    def utility_form(self, command):
        return self.household.utility_form(command)

    def submit_utility(self, form):
        return self.household.submit_utility(form)

    def catalogue_form(self, command):
        return self.household.catalogue_form(command)

    def submit_catalogue(self, form):
        return self.household.submit_catalogue(form)

    def enter_household_management(self):
        context = self.household.enter_household_management()
        self.household_settings.invalidate_confirmations()
        return context

    def list_household_management(self):
        return self.household.list_household_management()

    def archive_household(self, context, household_id):
        self.household.archive_household(context, household_id)
        self.household_settings.invalidate_confirmations()

    def validate_archive_final_reading(self, context, pending):
        self.validate_context(context)
        self.household.validate_archive_final_reading(context, pending)

    def restore_household(self, context, household_id):
        self.household.restore_household(context, household_id)
        self.household_settings.invalidate_confirmations()

    def delete_household(self, context, household_id, *, confirmed):
        self.household.delete_household(context, household_id, confirmed=confirmed)
        self.household_settings.invalidate_confirmations()

    def list_households(self):
        return self.household.list_households()

    def create_household(self, context, name, address=None):
        return self.household.create_household(context, name, address)

    def list_suppliers(self):
        return self.household.list_suppliers()

    def create_supplier(self, context, name):
        return self.household.create_supplier(context, name)

    def list_supplier_accounts(self):
        return self.household.list_supplier_accounts()

    def create_supplier_account(self, context, supplier_id, account_number):
        return self.household.create_supplier_account(context, supplier_id, account_number)

    def list_accounts(self):
        return self.household.list_accounts()

    def create_account(self, context, title, supplier_account_id=None):
        return self.household.create_account(context, title, supplier_account_id)

    def list_plans(self):
        return self.household.list_plans()

    def create_plan(self, context, preset_key, name, supplier_id=None, rates=None):
        return self.household.create_plan(context, preset_key, name, supplier_id, rates)

    def list_services(self):
        return self.household.list_services()

    def create_service(self, context, preset_key, title, effective_month, account_id, plan_id, *, submission_supplier_account_id=None, bindings=(), sort_order=0):
        return self.household.create_service(context, preset_key, title, effective_month, account_id, plan_id, submission_supplier_account_id=submission_supplier_account_id, bindings=bindings, sort_order=sort_order)

    def service_histories(self, service_id):
        return self.household.service_histories(service_id)

    def resolve_service(self, service_id, month):
        return self.household.resolve_service(service_id, month)

    def replace_service_bindings(self, context, service_id, bindings, *, expected_revision):
        return self.household.replace_service_bindings(context, service_id, bindings, expected_revision=expected_revision)

    def list_meters(self):
        return self.household.list_meters()

    def meter_creation_form(self, service_type_id, name, channels):
        return self.household.meter_creation_form(service_type_id, name, channels)

    def submit_meter_creation(self, form):
        return self.household.submit_meter_creation(form)

    def list_streams(self):
        return self.household.list_streams()

    def create_stream(self, context, channels):
        return self.household.create_stream(context, channels)

    def create_named_meter(self, context, name, channels):
        return self.household.create_named_meter(context, name, channels)

    def assignment_form(self, service_id, month):
        return self.household.assignment_form(service_id, month)

    def submit_assignment(self, form):
        return self.household.submit_assignment(form)

    def activity_form(self, service_id, month, *, active):
        return self.household.activity_form(service_id, month, active=active)

    def disconnection_form(self, service_id, final_month):
        return self.household.disconnection_form(service_id, final_month)

    def submit_activity(self, form):
        return self.household.submit_activity(form)

    def resume_form(self, service_id, month):
        return self.household.resume_form(service_id, month)

    def submit_resume(self, form, openings):
        return self.household.submit_resume(form, openings)

    def meter_form(self, stream_id, action):
        return self.household.meter_form(stream_id, action)

    def submit_meter(self, form, values):
        return self.household.submit_meter(form, values)

    def plan_form(self, plan_id):
        return self.household_settings.plan_form(plan_id)

    def preview_plan(self, form, edits):
        return self.household_settings.preview_plan(form, edits)

    def confirm_plan(self, preview, correct_all=False):
        return self.household_settings.confirm_plan(preview, correct_all)

    def cancel_plan(self, preview):
        return self.household_settings.cancel_plan(preview)

    def copy_plan(self, form, name):
        return self.household_settings.copy_plan(form, name)

    def defaults_form(self, service_id):
        return self.household_settings.defaults_form(service_id)

    def submit_defaults(self, form, values):
        return self.household_settings.submit_defaults(form, values)

    def account_payments(self, context, account_id):
        return self.household_finance.account_payments(context, account_id)

    def account_adjustments(self, context, account_id):
        return self.household_finance.account_adjustments(context, account_id)
