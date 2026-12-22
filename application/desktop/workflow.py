"""Framework-neutral household desktop workflows."""
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal

from application.catalogue_storage import (
    CatalogServiceCommand,
    CatalogServicePreparation,
    CatalogueStorage,
    ProviderAvailabilityNotice,
    ProviderCutoffPreparation,
    ProviderServiceCommand,
    ProviderServicePreparation,
    UtilityCatalogueCommand,
)
from application.desktop.billing_workflow import (
    DesktopHouseholdBillingWorkflow,
    HouseholdDesktopBilling,
    _household_financial_call,
)
from application.desktop.contract import *  # Re-export the established desktop API.
from application.desktop.contract import GettingStartedProgress, QuickReportCard
from application.desktop.household_contract import (
    AccountCorrectionForm,
    AccountReplacementPreview,
    UtilityCatalogueForm,
)
from application.desktop.household_workflow import DesktopHouseholdWorkflow
from application.desktop.metering_workflow import DesktopHouseholdMeteringProjection
from application.desktop.period_workflow import DesktopHouseholdPeriodWorkflow
from application.desktop.read_workflow import DesktopReadWorkflow
from application.desktop.settings_workflow import DesktopHouseholdSettingsWorkflow
from application.household_storage import (
    HouseholdPeriodDetails,
    HouseholdStreamInput,
    MeterBindingForm,
    MeterInstallation,
    MeterMetadata,
    NewPaymentAccount,
    ServiceChange,
    ServiceConfigurationPreparation,
    ServiceSetup,
)
from core.catalog import ChargeKind
from core.households import (
    HouseholdAccount,
    HouseholdContext,
    HouseholdError,
    HouseholdService,
    MeasurementBinding,
)
from core.metering_records import Supplier
from core.service_catalogue import (
    CatalogService,
    ProviderCutoff,
    ProviderOffering,
    ProviderService,
    ServiceTariffPlan,
    ServiceType,
    TariffPlan,
)
from core.settlement import AccountSettlement


class DesktopWorkflow:
    """Single application seam that wires independent desktop workflows."""

    def __init__(
        self, *, household: DesktopHouseholdWorkflow,
        catalogue: CatalogueStorage,
        household_finance: DesktopHouseholdBillingWorkflow,
        household_settings: DesktopHouseholdSettingsWorkflow,
        household_reader_factory: Callable[[str], object],
        household_ledger_factory: Callable[[str], object],
        export_builder, clock,
        quick_report_builder: Callable[[HouseholdPeriodDetails], tuple[QuickReportCard, ...]],
    ):
        self.household = household
        self._catalogue = catalogue
        self.household_finance = household_finance
        self.household_settings = household_settings
        self._household_reader_factory = household_reader_factory
        self._household_ledger_factory = household_ledger_factory
        self._clock = clock
        self._export_builder = export_builder
        self._quick_report_builder = quick_report_builder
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
            quick_report_builder=self._quick_report_builder,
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

    def period_form(self, period: str | None = None, *, installation_labels: bool = False, amend: bool = False) -> PeriodForm:
        self._selected_household()
        return self._period.period_form(period, installation_labels=installation_labels, amend=amend)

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

    def getting_started(self, screen: DashboardScreen) -> GettingStartedProgress:
        self.validate_context(screen.context)
        self._selected_household()
        month = self._clock().strftime('%Y-%m')
        connections = False
        tariffs_required = False
        metered_services = []
        for service in self.list_services():
            assignments, activities = self.service_histories(service.service_id)
            activity = max(
                (item for item in activities if item.effective_month <= month),
                key=lambda item: item.effective_month, default=None,
            )
            assignment = max(
                (item for item in assignments if item.effective_month <= month),
                key=lambda item: item.effective_month, default=None,
            )
            if activity is None or not activity.active or assignment is None:
                continue
            connections = True
            tariffs_required |= assignment.plan_id is not None
            requires_meter = assignment.billing_method == 'metered'
            if assignment.billing_method in (None, 'legacy_quantity') and assignment.plan_id is not None:
                plan = self.resolve_service(service.service_id, month).plan
                requires_meter = plan is not None and any(
                    component.kind is ChargeKind.METERED for component in plan.components
                )
            if requires_meter:
                metered_services.append(service.service_id)
        meters = all(self.household.service_meter_requirements_met(self.context, service_id, month)
                     for service_id in metered_services) if metered_services else any(
                         item.installed for item in self.meter_installations(self.context)
                     )
        return GettingStartedProgress(
            providers=bool(self.list_suppliers()),
            catalogue_services=bool(self.list_catalog_services()),
            tariffs=bool(self.list_plans()),
            meters=meters,
            connections=connections,
            charges=screen.has_saved_charge,
            tariffs_required=tariffs_required,
            meters_required=bool(metered_services),
        )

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

    def create_service_tariff_plan(self, record: ServiceTariffPlan) -> None:
        self._catalogue.create_service_tariff_plan(record)

    def list_service_tariff_plans(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ServiceTariffPlan, ...]:
        return self._catalogue.list_service_tariff_plans(provider_id, catalog_service_id)

    def list_catalog_services(self) -> tuple[CatalogService, ...]:
        return self._catalogue.list_catalog_services()

    def prepare_catalog_service(self, command: CatalogServiceCommand) -> CatalogServicePreparation:
        return self._catalogue.prepare_catalog_service(command)

    def commit_catalog_service(self, expected: CatalogServicePreparation) -> CatalogService:
        return self._catalogue.commit_catalog_service(expected)

    def save_catalog_service_with_providers(self, command: CatalogServiceCommand, existing_provider_ids: tuple[str, ...], new_provider_names: tuple[str, ...]) -> CatalogService:
        return self._catalogue.save_catalog_service_with_providers(command, existing_provider_ids, new_provider_names)

    def list_provider_services(self, provider_id: str | None = None, catalog_service_id: str | None = None) -> tuple[ProviderService, ...]:
        return self._catalogue.list_provider_services(provider_id, catalog_service_id)

    def list_provider_cutoffs(self) -> tuple[ProviderCutoff, ...]:
        return self._catalogue.list_provider_cutoffs()

    def prepare_provider_cutoff(self, cutoff: ProviderCutoff) -> ProviderCutoffPreparation:
        return self._catalogue.prepare_provider_cutoff(cutoff)

    def commit_provider_cutoff(self, expected: ProviderCutoffPreparation) -> ProviderCutoff:
        return self._catalogue.commit_provider_cutoff(expected)

    def list_available_provider_services(self, catalog_service_id: str, month: str) -> tuple[ProviderService, ...]:
        return self._catalogue.list_available_provider_services(catalog_service_id, month)

    def provider_availability_notices(self, household_id: str) -> tuple[ProviderAvailabilityNotice, ...]:
        return self._catalogue.provider_availability_notices(household_id)

    def prepare_provider_service(self, command: ProviderServiceCommand) -> ProviderServicePreparation:
        return self._catalogue.prepare_provider_service(command)

    def commit_provider_service(self, expected: ProviderServicePreparation) -> ProviderService:
        return self._catalogue.commit_provider_service(expected)

    def prepare_service(self, command: ServiceSetup | ServiceChange) -> ServiceConfigurationPreparation:
        self.household.validate_service_edit(command)
        if isinstance(command, ServiceChange) and command.dated_handoff is not None:
            if self.household.periods is None:
                raise HouseholdError('Немає доступу до обліку показників')
            return self.household.periods.prepare_provider_handoff(command)
        return self.household.storage.prepare_service(command)

    def commit_service(
        self, expected: ServiceConfigurationPreparation, *, readings: tuple[HouseholdStreamInput, ...] = (),
    ) -> HouseholdService:
        self.household.validate_service_edit(expected)
        if isinstance(expected.command, ServiceChange) and expected.command.dated_handoff is not None:
            if self.household.periods is None:
                raise HouseholdError('Немає доступу до обліку показників')
            return self.household.periods.commit_provider_handoff(expected, readings)
        if readings:
            raise HouseholdError('Кінцеві показники потрібні лише для датованої зміни постачальника')
        return self.household.storage.commit_service(expected)

    def list_service_types(self) -> tuple[ServiceType, ...]:
        return self._catalogue.list_service_types()

    def list_provider_offerings(self, provider_id: str | None = None, service_type_id: str | None = None) -> tuple[ProviderOffering, ...]:
        return tuple(
            offering for offering in self._catalogue.list_provider_offerings()
            if (provider_id is None or offering.provider_id == provider_id)
            and (service_type_id is None or offering.service_type_id == service_type_id)
        )

    def list_utility_plans(self, offering_id: str | None = None) -> tuple[TariffPlan, ...]:
        return self._catalogue.list_utility_plans(offering_id)

    def create_provider(self, name: str) -> Supplier:
        return self._catalogue.create_supplier(name)

    def rename_provider(self, provider_id: str, expected_name: str, name: str) -> Supplier:
        return self._catalogue.rename_supplier(provider_id, expected_name, name)

    def utility_form(self, command):
        return self.household.utility_form(command)

    def submit_utility(self, form):
        return self.household.submit_utility(form)

    def catalogue_form(self, command: UtilityCatalogueCommand) -> UtilityCatalogueForm:
        return UtilityCatalogueForm(self._catalogue.prepare_catalogue(command))

    def submit_catalogue(self, form: UtilityCatalogueForm) -> ServiceType | ProviderOffering | TariffPlan:
        return self._catalogue.commit_catalogue(form.preparation)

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

    def list_suppliers(self) -> tuple[Supplier, ...]:
        return self._catalogue.list_suppliers()

    def create_supplier(self, context: HouseholdContext, name: str) -> Supplier:
        self.household.require_context(context)
        return self._catalogue.create_supplier(name)

    def list_supplier_accounts(self):
        return self.household.list_supplier_accounts()

    def create_supplier_account(self, context, supplier_id, account_number):
        return self.household.create_supplier_account(context, supplier_id, account_number)

    def displaced_account_ids(self, context: HouseholdContext, service_id: str) -> tuple[str, ...]:
        return _household_financial_call(lambda: self.household.displaced_account_ids(context, service_id))

    def account_correction_form(self, context: HouseholdContext, account_id: str) -> AccountCorrectionForm:
        return _household_financial_call(lambda: self.household.account_correction_form(context, account_id))

    def submit_account_correction(self, form: AccountCorrectionForm, *, title: str, account_number: str | None) -> HouseholdAccount:
        return _household_financial_call(lambda: self.household.submit_account_correction(form, title=title, account_number=account_number))

    def preview_account_replacement(self, context: HouseholdContext, service: HouseholdService, effective_month: str, target: HouseholdAccount | NewPaymentAccount) -> AccountReplacementPreview:
        return _household_financial_call(lambda: self.household.preview_account_replacement(context, service, effective_month, target))

    def confirm_account_replacement(self, preview: AccountReplacementPreview) -> HouseholdService:
        return _household_financial_call(lambda: self.household.confirm_account_replacement(preview))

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

    def meter_binding_form(self, context: HouseholdContext, service_id: str, month: str) -> MeterBindingForm:
        return self.household.meter_binding_form(context, service_id, month)

    def submit_meter_bindings(self, form: MeterBindingForm, bindings: tuple[MeasurementBinding, ...]) -> HouseholdService:
        return self.household.submit_meter_bindings(form, bindings)

    def meter_installations(self, context: HouseholdContext) -> tuple[MeterInstallation, ...]:
        return self.household.meter_installations(context)

    def add_meter_installation(self, context: HouseholdContext, month: str, catalog_service_id: str, zone_count: int, metadata: MeterMetadata, openings: tuple[Decimal, ...]) -> MeterInstallation:
        return self.household.add_meter_installation(context, month, catalog_service_id, zone_count, metadata, openings)

    def edit_meter_installation(self, context: HouseholdContext, expected: MeterInstallation, metadata: MeterMetadata) -> MeterInstallation:
        return self.household.edit_meter_installation(context, expected, metadata)

    def remove_meter_installation(self, context: HouseholdContext, expected: MeterInstallation, month: str, finals: tuple[Decimal, ...], removed_on: date | None) -> MeterInstallation:
        return self.household.remove_meter_installation(context, expected, month, finals, removed_on)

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

    def create_named_meter(self, context, name, catalog_service_id, zone_count):
        return self.household.create_named_meter(context, name, catalog_service_id, zone_count)

    def assignment_form(self, service_id, month):
        return self.household.assignment_form(service_id, month)

    def submit_assignment(self, form):
        return self.household.submit_assignment(form)

    def activity_form(self, service_id, month, *, active):
        return self.household.activity_form(service_id, month, active=active)

    def terminal_form(self, service_id, closure_date, *, resource_stop):
        return self.household.terminal_form(service_id, closure_date, resource_stop=resource_stop)

    def submit_terminal(self, form, readings):
        return self.household.submit_terminal(form, readings)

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
