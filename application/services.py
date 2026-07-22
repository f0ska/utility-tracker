from core.defaults import QuantityDefaultUpdate
from core.accounts import AccountUpdate
from core.period_workflow import PaymentUpdate
from core.services import PaymentStatus
from core.payments import PaymentOptions, choose_payment_amount
from core.tariff_settings import TariffSettingKind
from core.tariff_workflow import RateUpdate
from adapters.excel_export import build_periods_workbook


class ApplicationServices:
    """Framework-neutral use cases consumed by GTK and future UI adapters."""

    def __init__(
        self, period_reader, period_editor, period_workflow,
        tariff_settings, tariff_workflow, quantity_defaults, accounts, clock,
    ):
        self._period_reader = period_reader
        self._period_editor = period_editor
        self._period_workflow = period_workflow
        self._tariff_settings = tariff_settings
        self._tariff_workflow = tariff_workflow
        self._quantity_defaults = quantity_defaults
        self._accounts = accounts
        self._clock = clock

    def list_periods(self):
        return self._period_reader.list_periods()

    def list_period_details(self, start_period=None, end_period=None):
        return self._period_reader.list_period_details(start_period, end_period)

    def export_workbook(self, start_period, end_period):
        periods = self.list_period_details(start_period, end_period)
        if not periods:
            return None
        return build_periods_workbook(periods, start_period, end_period)

    def period_details(self, period):
        return self._period_reader.get_period_details(period)

    def utility_details(self, period, service_key):
        return self._period_reader.get_utility_details(period, service_key)

    def period_utilities(self, period):
        return self._period_reader.get_utilities(period)

    def reminders(self):
        return self._period_reader.get_reminders()

    def edit_period(self, period):
        return self._period_editor.load(period)

    def save_period(self, period, utilities):
        return self._period_workflow.save(period, utilities)

    def amend_period_inputs(self, period, utilities):
        return self._period_workflow.amend_period_inputs(period, utilities)

    def delete_period(self, period):
        self._period_workflow.delete_period(period)

    def update_charges(self, period, billed_updates=(), payments=()):
        return self._period_workflow.update_charges(
            period, billed_updates=billed_updates, payments=payments,
        )

    def record_payment(self, period, service_key, amount, status):
        paid_date = (
            self._clock().date().isoformat()
            if status is PaymentStatus.PAID else None
        )
        self.update_charges(period, payments=(PaymentUpdate(
            service_key, amount, status, paid_date,
        ),))

    def payment_options(self, period, service_key):
        details = self.utility_details(period, service_key)
        if details is None:
            raise ValueError(f"Unknown utility charge: {period}/{service_key}")
        return PaymentOptions(details.calculated, details.billed)

    def pay(self, period, service_key, choice, custom_amount=None):
        amount = choose_payment_amount(
            self.payment_options(period, service_key), choice, custom_amount,
        )
        self.record_payment(period, service_key, amount, PaymentStatus.PAID)

    def accounts(self):
        return self._accounts.list()

    def save_accounts(self, values):
        self._accounts.save(tuple(
            AccountUpdate(key, value) for key, value in values.items()
        ))

    def tariff_settings(self, effective_period):
        return self._tariff_settings.list(effective_period)

    def has_unpaid(self, service_keys):
        return self._tariff_settings.has_unpaid(service_keys)

    def save_tariff_changes(self, changes, effective_period, recalculate_unpaid):
        changes = tuple(changes)
        rate_updates = tuple(
            RateUpdate(
                setting.service_key, setting.component_key,
                effective_period, value,
            )
            for setting, value in changes
            if setting.kind is TariffSettingKind.RATE
        )
        default_updates = tuple(
            QuantityDefaultUpdate(
                setting.service_key, setting.component_key, value,
            )
            for setting, value in changes
            if setting.kind is TariffSettingKind.QUANTITY_DEFAULT
        )
        if rate_updates and default_updates:
            raise ValueError("Rate and quantity-default changes require separate batches")
        if rate_updates:
            self._tariff_workflow.apply(
                rate_updates, recalculate_unpaid=recalculate_unpaid,
            )
        elif default_updates:
            self._quantity_defaults.save(default_updates)
