"""Assemble the shared desktop application and its concrete dependencies."""
from dataclasses import dataclass

from adapters.excel_export import build_periods_workbook
from adapters.household_ledger import HouseholdLedger
from adapters.household_metering import HouseholdMetering
from adapters.household_periods import HouseholdPeriodReader, HouseholdPeriods
from adapters.household_tariffs import HouseholdTariffs
from adapters.sqlite_households import SQLiteHouseholds
from application.desktop.billing_workflow import DesktopHouseholdBillingWorkflow
from application.desktop.household_workflow import DesktopHouseholdWorkflow, kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from application.desktop.settings_workflow import DesktopHouseholdSettingsWorkflow
from application.desktop.workflow import DesktopWorkflow
from presentation.quick_report import build_quick_report

__all__ = ["DesktopApplication", "build_desktop_application", "build_desktop_workflow"]


@dataclass(frozen=True)
class DesktopApplication:
    workflows: DesktopWorkflows


def build_desktop_workflow(
    connection_factory=None, clock=kyiv_clock,
    export_builder=build_periods_workbook,
    database=None,
) -> DesktopWorkflow:
    if connection_factory is None:
        import db
        initialization_now = clock()
        db.init_db(database, now=initialization_now, desktop=True)
        connection_factory = db.connection_factory(database)
    import db_metering

    with connection_factory() as conn:
        db_metering.initialize(conn)
    households = SQLiteHouseholds(connection_factory, desktop_clock=clock)
    households.initialize()
    periods = HouseholdPeriods(households)
    selection = DesktopHouseholdWorkflow(households, periods, HouseholdMetering(households, clock), clock=clock)
    def ledger_factory(household_id):
        return HouseholdLedger(households, household_id)
    return DesktopWorkflow(
        household=selection,
        catalogue=households,
        household_finance=DesktopHouseholdBillingWorkflow(selection, ledger_factory),
        household_settings=DesktopHouseholdSettingsWorkflow(selection, households, HouseholdTariffs(households, clock)),
        household_reader_factory=lambda household_id: HouseholdPeriodReader(periods, household_id),
        household_ledger_factory=ledger_factory,
        export_builder=export_builder,
        quick_report_builder=build_quick_report,
        clock=clock,
    )


def build_desktop_application(
    connection_factory=None,
    clock=kyiv_clock,
    database=None,
) -> DesktopApplication:
    return DesktopApplication(build_desktop_workflow(connection_factory=connection_factory, clock=clock, database=database))
