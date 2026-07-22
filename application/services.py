from core.accounts import AccountUpdate
from adapters.excel_export import build_periods_workbook


class ApplicationServices:
    """Framework-neutral use cases consumed by GTK and future UI adapters."""

    def __init__(
        self, period_reader, accounts,
    ):
        self._period_reader = period_reader
        self._accounts = accounts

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

    def accounts(self):
        return self._accounts.list()

    def save_accounts(self, values):
        self._accounts.save(tuple(
            AccountUpdate(key, value) for key, value in values.items()
        ))
