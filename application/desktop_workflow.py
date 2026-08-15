"""Compatibility facade for framework-neutral desktop workflows."""

from application.desktop_billing_workflow import DesktopBillingWorkflow
from application.desktop_contract import *  # Re-export the established desktop API.
from application.desktop_period_workflow import DesktopPeriodWorkflow
from application.desktop_read_workflow import DesktopReadWorkflow
from application.desktop_settings_workflow import DesktopSettingsWorkflow
from core.settlement import AccountSettlement


class DesktopWorkflow:
    """Single application seam that wires independent desktop workflows."""

    def __init__(
        self, period_reader, period_editor, period_workflow,
        tariff_settings, tariff_workflow, quantity_defaults, accounts,
        account_ledger, export_builder, clock,
    ):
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

    def account_settlement(self, account_key: str) -> AccountSettlement:
        return self._billing.account_settlement(account_key)

    def balance_adjustment_form(
        self,
        account_key: str,
    ) -> BalanceAdjustmentForm:
        return self._billing.balance_adjustment_form(account_key)

    def submit_balance_adjustment(
        self,
        command: SubmitBalanceAdjustment,
    ) -> MutationResult:
        return self._billing.submit_balance_adjustment(command)

    def cancel_balance_adjustment(
        self,
        command: SubmitBalanceAdjustmentCancellation,
    ) -> MutationResult:
        return self._billing.cancel_balance_adjustment(command)

    def period_form(self, period: str | None = None) -> PeriodForm:
        return self._period.period_form(period)

    def submit_period(self, command: SubmitPeriod) -> MutationResult:
        return self._period.submit_period(command)

    def cancel_confirmation(self, token: str) -> None:
        return self._settings.cancel_confirmation(token)

    def billed_form(self, period: str, service_key: str) -> BilledForm:
        return self._billing.billed_form(period, service_key)

    def submit_billed(self, command: SubmitBilled) -> MutationResult:
        return self._billing.submit_billed(command)

    def payment_form(self, period: str, service_key: str) -> PaymentForm:
        return self._billing.payment_form(period, service_key)

    def submit_payment(self, command: SubmitPayment) -> MutationResult:
        return self._billing.submit_payment(command)

    def payment_cancellation_form(
        self,
        period: str,
        service_key: str,
    ) -> PaymentCancellationForm:
        return self._billing.payment_cancellation_form(period, service_key)

    def cancel_payment(
        self,
        command: SubmitPaymentCancellation,
    ) -> MutationResult:
        return self._billing.cancel_payment(command)

    def skip_payment(self, period: str, service_key: str) -> MutationResult:
        return self._billing.skip_payment(period, service_key)

    def cancel_skip(self, period: str, service_key: str) -> MutationResult:
        return self._billing.cancel_skip(period, service_key)

    def tariff_form(
        self, effective_date: str | None = None, account_key: str | None = None,
    ) -> TariffForm:
        return self._settings.tariff_form(effective_date, account_key)

    def submit_tariffs(
        self,
        command: SubmitTariffs | LegacySubmitTariffs,
    ) -> MutationResult | RecalculationRequest:
        return self._settings.submit_tariffs(command)

    def quantity_defaults_form(self) -> QuantityDefaultsForm:
        return self._settings.quantity_defaults_form()

    def submit_quantity_defaults(
        self, command: SubmitQuantityDefaults,
    ) -> MutationResult:
        return self._settings.submit_quantity_defaults(command)

    def resolve_tariff_recalculation(
        self,
        token: str,
        recalculate: bool,
    ) -> MutationResult:
        return self._settings.resolve_tariff_recalculation(token, recalculate)

    def account_form(self) -> AccountForm:
        return self._settings.account_form()

    def submit_accounts(self, command: SubmitAccounts) -> MutationResult:
        return self._settings.submit_accounts(command)

    def dashboard(self) -> DashboardScreen:
        return self._read_workflow.dashboard()

    def history(self) -> HistoryScreen:
        return self._read_workflow.history()

    def details(self, period: str) -> DetailsScreen:
        return self._read_workflow.details(period)

    def quick_report(self, period: str) -> QuickReportScreen:
        return self._read_workflow.quick_report(period)

    def export_form(self) -> ExportForm:
        return self._read_workflow.export_form()

    def build_export(self, command: SubmitExport) -> ExportArtifact:
        return self._read_workflow.build_export(command)
