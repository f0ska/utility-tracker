from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from adapters.excel_export import build_periods_workbook
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.household_tariffs import HouseholdTariffs
from adapters.normalized_periods import NormalizedPeriodReader
from adapters.normalized_tariff_workflow import SQLiteNormalizedTariffWorkflow
from adapters.normalized_workflow import SQLiteNormalizedPeriodWorkflow
from adapters.period_editor import SQLitePeriodEditor
from adapters.sqlite_account_ledger import SQLiteAccountLedger
from adapters.sqlite_accounts import SQLiteAccounts
from adapters.sqlite_defaults import SQLiteQuantityDefaults
from adapters.sqlite_households import SQLiteHouseholds
from adapters.sqlite_metering import SQLiteMetering
from adapters.tariff_settings import SQLiteTariffSettingsReader
from application.desktop_billing_workflow import DesktopHouseholdBillingWorkflow
from application.desktop_household_workflow import DesktopHouseholdWorkflow
from application.desktop_interfaces import DesktopWorkflows
from application.desktop_metering_workflow import DesktopMeteringWorkflow
from application.desktop_settings_workflow import DesktopHouseholdSettingsWorkflow
from application.desktop_workflow import DesktopWorkflow


@dataclass(frozen=True)
class DesktopApplication:
    workflows: DesktopWorkflows


def kyiv_clock() -> datetime:
    return datetime.now(ZoneInfo("Europe/Kyiv"))


def build_desktop_workflow(
    connection_factory=None, clock=kyiv_clock,
    export_builder=build_periods_workbook,
    database=None,
) -> DesktopWorkflow:
    if connection_factory is None:
        import db
        initialization_now = clock()
        db.init_db(database, now=initialization_now)
        connection_factory = db.connection_factory(database)
    metering = SQLiteMetering(connection_factory)
    metering.initialize()
    households = SQLiteHouseholds(connection_factory, desktop_clock=clock)
    households.initialize()
    periods = HouseholdPeriods(households)
    selection = DesktopHouseholdWorkflow(households, periods, HouseholdMetering(households, clock))
    def ledger_factory(household_id):
        return HouseholdLedger(households, household_id)
    return DesktopWorkflow(
        household=selection,
        household_finance=DesktopHouseholdBillingWorkflow(selection, ledger_factory),
        household_settings=DesktopHouseholdSettingsWorkflow(selection, households, HouseholdTariffs(households, clock)),
        household_reader_factory=lambda household_id: HouseholdPeriodReader(periods, household_id),
        household_ledger_factory=ledger_factory,
        metering=DesktopMeteringWorkflow(metering, clock),
        period_reader=NormalizedPeriodReader(connection_factory),
        period_editor=SQLitePeriodEditor(connection_factory, clock),
        period_workflow=SQLiteNormalizedPeriodWorkflow(connection_factory, clock),
        tariff_settings=SQLiteTariffSettingsReader(connection_factory),
        tariff_workflow=SQLiteNormalizedTariffWorkflow(connection_factory, clock),
        quantity_defaults=SQLiteQuantityDefaults(connection_factory),
        accounts=SQLiteAccounts(connection_factory),
        account_ledger=SQLiteAccountLedger(connection_factory),
        export_builder=export_builder,
        clock=clock,
    )


def build_desktop_application(
    connection_factory=None,
    clock=kyiv_clock,
    database=None,
) -> DesktopApplication:
    return DesktopApplication(build_desktop_workflow(connection_factory=connection_factory, clock=clock, database=database))
