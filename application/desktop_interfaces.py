from typing import Protocol

from application.desktop_contract import (
    AccountForm,
    BalanceAdjustmentForm,
    BilledForm,
    DashboardScreen,
    DetailsScreen,
    ExportArtifact,
    ExportForm,
    HistoryScreen,
    LegacySubmitTariffs,
    MutationResult,
    PaymentCancellationForm,
    PaymentForm,
    PeriodForm,
    QuantityDefaultsForm,
    QuickReportScreen,
    RecalculationRequest,
    SubmitAccounts,
    SubmitBalanceAdjustment,
    SubmitBalanceAdjustmentCancellation,
    SubmitBilled,
    SubmitExport,
    SubmitPayment,
    SubmitPaymentCancellation,
    SubmitPeriod,
    SubmitQuantityDefaults,
    SubmitTariffs,
    TariffForm,
)
from application.desktop_metering_contract import (
    MeteringBindingForm,
    MeteringScreen,
    MeterPreparation,
    SubmitMeteringBinding,
    SubmitMeteringPreparation,
)
from core.settlement import AccountSettlement


class DesktopReadWorkflows(Protocol):
    def dashboard(self) -> DashboardScreen: ...

    def history(self) -> HistoryScreen: ...

    def details(self, period: str) -> DetailsScreen: ...

    def quick_report(self, period: str) -> QuickReportScreen: ...

    def export_form(self) -> ExportForm: ...

    def build_export(self, command: SubmitExport) -> ExportArtifact: ...


class DesktopPeriodWorkflows(Protocol):
    def period_form(self, period: str | None = None) -> PeriodForm: ...

    def submit_period(self, command: SubmitPeriod) -> MutationResult: ...


class DesktopBillingWorkflows(Protocol):
    def account_settlement(self, account_key: str) -> AccountSettlement: ...

    def balance_adjustment_form(
        self,
        account_key: str,
    ) -> BalanceAdjustmentForm: ...

    def submit_balance_adjustment(
        self,
        command: SubmitBalanceAdjustment,
    ) -> MutationResult: ...

    def cancel_balance_adjustment(
        self,
        command: SubmitBalanceAdjustmentCancellation,
    ) -> MutationResult: ...

    def billed_form(self, period: str, service_key: str) -> BilledForm: ...

    def submit_billed(self, command: SubmitBilled) -> MutationResult: ...

    def payment_form(self, period: str, service_key: str) -> PaymentForm: ...

    def submit_payment(self, command: SubmitPayment) -> MutationResult: ...

    def payment_cancellation_form(
        self,
        period: str,
        service_key: str,
    ) -> PaymentCancellationForm: ...

    def cancel_payment(
        self,
        command: SubmitPaymentCancellation,
    ) -> MutationResult: ...

    def skip_payment(self, period: str, service_key: str) -> MutationResult: ...

    def cancel_skip(self, period: str, service_key: str) -> MutationResult: ...


class DesktopSettingsWorkflows(Protocol):
    def cancel_confirmation(self, token: str) -> None: ...

    def tariff_form(
        self, effective_date: str | None = None, account_key: str | None = None,
    ) -> TariffForm: ...

    def submit_tariffs(
        self,
        command: SubmitTariffs | LegacySubmitTariffs,
    ) -> MutationResult | RecalculationRequest: ...

    def quantity_defaults_form(self) -> QuantityDefaultsForm: ...

    def submit_quantity_defaults(self, command: SubmitQuantityDefaults) -> MutationResult: ...

    def resolve_tariff_recalculation(
        self,
        token: str,
        recalculate: bool,
    ) -> MutationResult: ...

    def account_form(self) -> AccountForm: ...

    def submit_accounts(self, command: SubmitAccounts) -> MutationResult: ...


class DesktopMeteringWorkflows(Protocol):
    def metering_screen(self, household_id: str | None = None) -> MeteringScreen: ...
    def create_metering_household(self, name: str, address: str = '') -> MutationResult: ...
    def create_metering_supplier(self, name: str) -> MutationResult: ...
    def create_metering_account(self, household_id: str, supplier_id: str, account_number: str) -> MutationResult: ...
    def create_metering_stream(self, household_id: str, service_key: str) -> MutationResult: ...
    def metering_binding_form(self, household_id: str, service_key: str) -> MeteringBindingForm: ...
    def submit_metering_binding(self, command: SubmitMeteringBinding) -> MutationResult: ...
    def prepare_adoption(self, household_id: str, stream_id: str, meter_present: bool) -> MeterPreparation: ...
    def prepare_operation(self, household_id: str, stream_id: str, action: str) -> MeterPreparation: ...
    def submit_metering_preparation(self, command: SubmitMeteringPreparation) -> MutationResult: ...


class DesktopWorkflows(
    DesktopMeteringWorkflows,
    DesktopReadWorkflows,
    DesktopPeriodWorkflows,
    DesktopBillingWorkflows,
    DesktopSettingsWorkflows,
    Protocol,
):
    """Complete desktop workflow interface used only at the composition root."""
